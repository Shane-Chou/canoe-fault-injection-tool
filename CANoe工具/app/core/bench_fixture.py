"""Private CANoe Simulated Bus fixture for the two bundled TxBench teaching messages."""
import hashlib
from pathlib import Path
import re
from xml.etree import ElementTree

from app import EXAMPLES

SAMPLE = EXAMPLES / 'examples' / 'TxBench'
DBC = '597a4bb8bb3ce38ed907958e65a0e0648673649fdb34b831739c9d2fdfe6d79f'
CFG = '12fa4d44e218e92f25d7b000f3d16e0570b9ed75a0cefa2b59bb851d12b6e292'
ENGINE = '0c08c2542676d2a8d400fbc7322c6da465577c158618acac0c4be4031fa0560e'
PROFILE = '60e0f17cf800464b759dbc5d4266c3490bce36c83fc425b7f344d861d42d59fe'
NAMES = ('BenchStatus', 'BenchDetail')
# Slots 0/1 handle CRC, slots 2/3 independently handle counters.
SLOTS = range(2*len(NAMES))
FIELDS = ('Kind', 'Mode', 'Value', 'Limit', 'Ticket', 'Echo', 'Frames')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def matches(model, rules):
    if model.digest != DBC or Path(model.path).resolve() != (SAMPLE/'testTFS.dbc').resolve():
        return False
    from .tx_protection import read_profile
    profile = SAMPLE / 'rules.json'
    return (profile.is_file() and digest(profile) == PROFILE and
            list(rules) == read_profile(profile, model))


def stage_fixture(source, working):
    """Extend only the private copy. Vector length counts bytes after CRLF normalization."""
    if (source.resolve() != (SAMPLE/'Configuration2.cfg').resolve() or
            digest(source) != CFG or digest(working.parent/'engine.can') != ENGINE or
            digest(working.parent/'testTFS.dbc') != DBC):
        return False
    if working.resolve() == source.resolve() or not working.parent.name.startswith('run-'):
        raise ValueError('TxBench 仅可在运行副本中加载')
    raw = working.read_bytes()
    m = re.search(rb'VSVConfigurationStreamer 3 Begin_Of_Object\r\n1\r\n(\d+)\r\n(.*?</systemvariables>)',raw,re.S)
    if not m or len(m[2].replace(b'\r\n',b'\n')) != int(m[1]):
        raise ValueError('TxBench 系统变量区长度不符')
    lines = ['    <namespace name="TxBenchLab" comment="" interface="">']
    for slot in SLOTS:
        for field in FIELDS:
            lines.append(f'      <variable anlyzLocal="2" readOnly="false" valueSequence="false" unit="" name="{field}{slot}" comment="" bitcount="32" isSigned="true" encoding="65001" type="int" startValue="0" />')
    lines.append('    </namespace>')
    anchor = b'  </namespace>\r\n</systemvariables>'
    xml = m[2].replace(anchor, '\r\n'.join(lines).encode('ascii')+b'\r\n'+anchor)
    tree = ElementTree.fromstring(xml)
    if len(tree.findall('./namespace/namespace[@name="TxBenchLab"]/variable')) != len(SLOTS)*len(FIELDS):
        raise ValueError('TxBench 控制变量创建失败')
    length = str(len(xml.replace(b'\r\n',b'\n'))).encode()
    working.write_bytes(raw[:m.start(1)] + length + b'\r\n' + xml + raw[m.end(2):])
    return True


# This fixture is embedded exclusively in the disposable copy of TxBench/engine.can.
# Its two clocks still belong to the original 100 ms timer. No receive handler.
DECL = """
  long labTicket[4], labKind[4], labMode[4], labValue[4], labLimit[4], labFrames[4];
  long labSeed[4], labPrevious[4], labValid[4], labHold[4];
"""

FUNCTIONS = """
long labRead(long slot, char field[])
{
  char labKey[32];
  long x;
  snprintf(labKey, elcount(labKey), "%s%d", field, slot);
  sysGetVariableInt("TxBenchLab", labKey, x);
  return x;
}

void labWrite(long slot, char field[], long x)
{
  char labKey[32];
  snprintf(labKey, elcount(labKey), "%s%d", field, slot);
  sysSetVariableInt("TxBenchLab", labKey, x);
}

void labBegin(long slot)
{
  long ticket;
  ticket = labRead(slot, "Ticket");
  if (ticket == labTicket[slot]) return;
  labTicket[slot] = ticket;
  labKind[slot] = labRead(slot, "Kind");
  labMode[slot] = labRead(slot, "Mode");
  labValue[slot] = labRead(slot, "Value");
  labLimit[slot] = labRead(slot, "Limit");
  labSeed[slot] = 261;
  labFrames[slot] = 0;
}

long labSample(long slot, long kind, long normal, long span)
{
  long x;
  x = normal;
  if (labKind[slot] == kind && (labLimit[slot] < 0 || labFrames[slot] < labLimit[slot]))
  {
    if (labMode[slot] == 0) x = labValue[slot];
    if (labMode[slot] == 1)
    {
      if (labFrames[slot] == 0)
      {
        labHold[slot] = normal;
        if (labValid[slot]) labHold[slot] = labPrevious[slot];
      }
      x = labHold[slot];
    }
    if (labMode[slot] == 2)
    {
      labSeed[slot] = (labSeed[slot] * 25173 + 13849) & 65535;
      x = (normal + 1 + labSeed[slot] % (span - 1)) % span;
    }
    if (labMode[slot] == 3) x = (normal + span + labValue[slot]) % span;
  }
  labPrevious[slot] = x;
  labValid[slot] = 1;
  return x;
}

void labEmitted(long slot)
{
  if (labTicket[slot] == 0) return;
  if (labKind[slot] == 0)
  {
    labWrite(slot, "Echo", labTicket[slot]);
    labKind[slot] = -1;
    return;
  }
  if (labKind[slot] < 0 || (labLimit[slot] >= 0 && labFrames[slot] >= labLimit[slot])) return;
  labFrames[slot] = labFrames[slot] + 1;
  labWrite(slot, "Frames", labFrames[slot]);
  if (labFrames[slot] == 1) labWrite(slot, "Echo", labTicket[slot]);
}
"""


def attach_fixture(work):
    path = work.workspace/'engine.can'
    if set(work.changes) != {path} or digest(path) != ENGINE:
        raise ValueError('TxBench 示例发送节点版本不一致')
    original, code = work.changes[path]
    if hashlib.sha256(original).hexdigest() != ENGINE:
        raise ValueError('TxBench 发送副本已改变')
    def insert(old, new):
        nonlocal code
        if code.count(old) != 1:
            raise ValueError('无法定位 TxBench 的独立测试点')
        code = code.replace(old, new)
    decl = DECL.replace('\n','\r\n').encode()
    funcs = FUNCTIONS.replace('\n','\r\n').encode()
    insert(b'  dword FB26Tx0n0 =',decl+b'  dword FB26Tx0n0 =')
    insert(b'void FB26Tx0()', funcs+b'void FB26Tx0()')
    for slot, (symbol, modulus, width) in enumerate((('benchA',16,256),('benchB',15,65536))):
        first = f'  {symbol}.byte({0 if slot == 0 else 3}) ='.encode()
        var = f'FB26Tx{slot}n0'
        insert(first, f'  labBegin({slot}); labBegin({slot+2});\r\n  {var} = labSample({slot+2}, 2, {var}, {modulus});\r\n'.encode()+first)
        crc = f'  {symbol}.byte({7 if slot == 0 else 0}) ='.encode()
        insert(crc, f'  v = labSample({slot}, 1, v, {width});\r\n'.encode()+crc)
        end = f'output({symbol});'.encode()
        insert(end, end+f' labEmitted({slot}); labEmitted({slot+2});'.encode())
    reset = ''.join(f' labWrite({i}, "{field}", 0);\r\n' for i in SLOTS for field in ('Ticket','Echo','Frames'))
    insert(b'on start\r\n{', b'on start\r\n{\r\n'+reset.encode())
    work.changes[path] = original, code
