import json
from pathlib import Path
def name(p):
 return (p/'comm').read_text().strip()
names={}
for p in Path('/proc').glob('[0-9]*'):
 try: names[p]=name(p)
 except FileNotFoundError:continue
envd=[p for p,n in names.items() if n=='envd']
assert len(envd)==1
env=(envd[0]/'environ').read_bytes().split(b'\0')
tcp=[p for p in (Path('/proc/net/tcp'),Path('/proc/net/tcp6')) if p.exists()]
listeners=[int(line.split()[1].rsplit(':',1)[1],16) for p in tcp for line in p.read_text().splitlines()[1:] if line.split()[3]=='0A']
r=dict(envdCount=len(envd),execdCount=sum(n=='execd' for n in names.values()),EXECD_INIT=any(v.startswith(b'EXECD_INIT=') for v in env),listener44772=44772 in listeners,listener49983=49983 in listeners,tcpTables=len(tcp)); print(json.dumps(r))
assert r['execdCount']==0 and not r['EXECD_INIT'] and not r['listener44772'] and r['listener49983']
