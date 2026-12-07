"""Render the studio. Run python update.py --demo for local sample artwork."""
import os, sys, json, urllib.request, urllib.parse, urllib.error, random, math
import re, io, tokenize, subprocess, tempfile, difflib
from pathlib import Path, PurePosixPath
from collections import Counter
from html import escape
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
ROOT=Path(__file__).resolve().parent
ASSETS=ROOT/'assets'; ASSETS.mkdir(exist_ok=True)

def request(url, payload=None, github=False):
    headers={'User-Agent':'embedded-ai-studio','Accept':'application/json'}
    if github and os.getenv('GH_TOKEN'): headers['Authorization']='Bearer '+os.environ['GH_TOKEN']
    if payload: headers['Content-Type']='application/json'
    req=urllib.request.Request(url, data=json.dumps(payload).encode() if payload else None,headers=headers)
    with urllib.request.urlopen(req,timeout=25) as response: return json.load(response)

def github(path): return request('https://api.github.com'+path,github=True)

# Language metrics: public original repositories, default branch only.
# Codebase = nonblank, non-comment physical source lines. Activity = added
# and removed normalized source lines in the owner's non-merge commits.
# No notebook outputs, generated disassemblies, build or vendor directories.
ACTIVITY_DAYS = 30
EXTENSIONS = {
    '.c':'C', '.cc':'C++', '.cpp':'C++', '.cxx':'C++', '.c++':'C++',
    '.hpp':'C++', '.hh':'C++', '.hxx':'C++', '.ipp':'C++', '.tpp':'C++',
    '.h':'C/C++ hdr', '.py':'Python', '.pyw':'Python', '.m':'MATLAB',
    '.s':'Assembly', '.asm':'Assembly', '.rs':'Rust', '.go':'Go',
    '.java':'Java', '.js':'JavaScript', '.jsx':'JavaScript', '.ts':'TypeScript',
    '.tsx':'TypeScript', '.cs':'C#', '.sh':'Shell', '.bash':'Shell',
    '.v':'Verilog', '.sv':'Verilog', '.vhd':'VHDL', '.vhdl':'VHDL',
    '.cu':'CUDA', '.cuh':'CUDA', '.r':'R', '.jl':'Julia', '.lua':'Lua',
    '.f':'Fortran', '.f90':'Fortran', '.f95':'Fortran', '.rb':'Ruby',
    '.kt':'Kotlin', '.swift':'Swift', '.ino':'C++', '.cmake':'CMake',
}
EXCLUDED_DIRS = {'build','dist','out','_build','cmake-build-debug','cmake-build-release',
    'vendor','vendors','third_party','third-party','thirdparty','external','extern',
    'node_modules','managed_components','__pycache__','.venv','venv',
    '.ipynb_checkpoints','.git','.github','generated','disassembly','disassemblies'}
NOTEBOOK_LANGS = {'python':'Python','python3':'Python','python2':'Python',
    'ipython':'Python','c':'C','c++':'C++','cpp':'C++','cxx':'C++',
    'matlab':'MATLAB','octave':'MATLAB','julia':'Julia','r':'R','rust':'Rust',
    'bash':'Shell','sh':'Shell','javascript':'JavaScript','typescript':'TypeScript'}
C_STYLE = {'C','C++','C/C++ hdr','CUDA','Rust','Go','Java','JavaScript',
    'TypeScript','C#','Verilog','Kotlin','Swift'}
# Preserve quoted strings while removing C-style comments, including multiline ones.
C_TOKENS = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|/\*[\s\S]*?(?:\*/|\Z)|//[^\n]*')


def candidate(path):
    p = PurePosixPath(path)
    if any(part.lower() in EXCLUDED_DIRS or part.lower().startswith('cmake-build-')
           for part in p.parts[:-1]):
        return False
    return p.suffix.lower() in EXTENSIONS or p.suffix.lower() == '.ipynb' or p.name == 'CMakeLists.txt'


def strip_hash_comments(text):
    # tokenize respects quoted # characters and multiline Python strings.
    lines = text.splitlines()
    complete = True
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                row, col = tok.start
                lines[row-1] = lines[row-1][:col]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        # Incomplete cells / intermediate commits can be invalid Python.
        # Any already-tokenized comments remain removed.
        complete = False
    return [line.strip() for line in lines if line.strip() and (complete or not line.lstrip().startswith('#'))]


def source_lines(text, lang):
    if lang in C_STYLE:
        text = C_TOKENS.sub(lambda m: (' ' + '\n'*m.group().count('\n'))
                           if m.group().startswith(('/*','//')) else m.group(), text)
    elif lang == 'Python':
        return strip_hash_comments(text)
    elif lang == 'MATLAB':
        text = re.sub(r'(?ms)^\s*%\{.*?^\s*%\}', '', text)
        text = re.sub(r"'(?:''|[^'\n])*'|\"(?:\"\"|[^\"\n])*\"|%[^\n]*",
                      lambda m: '' if m.group().startswith('%') else m.group(), text)
    elif lang == 'Assembly':
        # # can also mean an ARM immediate: only treat it as a full-line comment.
        text = re.sub(r'(?m)^\s*(?:#|;|@|//)[^\n]*', '', text)
        text = re.sub(r'/\*[\s\S]*?(?:\*/|\Z)', lambda m:'\n'*m.group().count('\n'), text)
    elif lang in {'Shell','R','Julia','Ruby','CMake'}:
        text = re.sub(r'(?m)^\s*#[^\n]*', '', text)
    elif lang in {'VHDL','Lua'}:
        text = re.sub(r'(?m)^\s*--[^\n]*', '', text)
    elif lang == 'Fortran':
        text = re.sub(r'(?m)^\s*![^\n]*', '', text)
    return [line.strip() for line in text.splitlines() if line.strip()]


def code_content(path, raw):
    """Return (language, normalized source lines), ignoring non-source data."""
    if not candidate(path) or not raw or b'\x00' in raw:
        return None, []
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return None, []
    ext = PurePosixPath(path).suffix.lower()
    if ext == '.ipynb':
        try:
            nb = json.loads(text)
            meta = nb.get('metadata', {})
            name = (meta.get('language_info', {}).get('name') or
                    meta.get('kernelspec', {}).get('language') or
                    meta.get('kernelspec', {}).get('name') or '').lower()
            lang = NOTEBOOK_LANGS.get(name)
            if not lang:
                return None, []  # Do not guess an unknown kernel language.
            lines = []
            for cell in nb.get('cells', []):
                if cell.get('cell_type') == 'code':
                    src = cell.get('source', '')
                    lines.extend(source_lines(''.join(src), lang))
            return lang, lines
        except (ValueError, TypeError, AttributeError):
            return None, []
    lang = EXTENSIONS.get(ext, 'CMake' if PurePosixPath(path).name=='CMakeLists.txt' else None)
    # Git-tracked objdump listings often use .s/.asm rather than .txt.
    if lang == 'Assembly' and (re.search(r'(?mi)^\s*Disassembly of section\b|file format\s+\S+', text)
            or len(re.findall(r'(?m)^\s*[0-9a-fA-F]+:\s+[0-9a-fA-F]{2,8}\s', text)) >= 3):
        return None, []
    # Common generated-file declarations; .gitattributes handled separately.
    if re.search(r'(?im)^(?:\s*(?://|#|/\*|\*|;|%)\s*)[^\n]*(?:automatically generated|auto-generated|generated file.*do not edit|generated by .*do not edit)', '\n'.join(text.splitlines()[:15])):
        return None, []
    return lang, source_lines(text, lang) if lang else []


def git_run(repo, *args, data=None, timeout=120):
    # Only read Git objects; never check out or execute repository code.
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM='1')
    return subprocess.run(['git', '-C', str(repo), *args], input=data,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=True, timeout=timeout, env=env).stdout


def tracked_paths(repo, rev):
    entries = git_run(repo, 'ls-tree', '-r', '-z', rev).split(b'\0')
    result = []
    for entry in entries:
        if not entry:
            continue
        meta, path = entry.split(b'\t', 1)
        mode, typ, oid = meta.split()
        name = path.decode('utf-8', 'surrogateescape')
        if typ == b'blob' and mode in (b'100644', b'100755') and candidate(name):
            result.append(name)
    return result


def allowed_paths(repo, rev, paths):
    if not paths or rev is None:
        return set()
    # Honor explicit Linguist exclusion attributes at each scanned revision.
    # Extension-based language detection is intentional (e.g. .c stays C).
    attrs = ('linguist-generated','linguist-vendored','linguist-documentation')
    raw = git_run(repo, 'check-attr', '--source='+rev, '-z', '--stdin', *attrs,
                  data=b'\0'.join(p.encode('utf-8','surrogateescape') for p in paths)+b'\0')
    fields = raw.split(b'\0')
    blocked = set()
    for i in range(0,len(fields)-1,3):
        path, attr, val = fields[i:i+3]
        if val.lower() in (b'set', b'true', b'1', b'yes'):
            blocked.add(path.decode('utf-8','surrogateescape'))
    return set(paths)-blocked


def read_source(repo, rev, path, allowed):
    if not rev or path not in allowed:
        return None, []
    # Missing files on one side of a change are normal.
    try:
        raw = git_run(repo, 'show', rev+':'+path)
    except subprocess.CalledProcessError as exc:
        if b'does not exist in' in exc.stderr or b'exists on disk, but not in' in exc.stderr:
            return None, []
        raise
    return code_content(path, raw)


def change_counts(old, new):
    a, x = old; b, y = new
    result = Counter()
    if a != b:
        if a and x: result[a] += len(x)
        if b and y: result[b] += len(y)
    elif a and x != y:
        # Compare code-only lines, so notebook output and comment-only edits
        # do not count. Replacements contribute a deletion and an addition.
        for op,i,j,k,l in difflib.SequenceMatcher(None,x,y,autojunk=False).get_opcodes():
            if op != 'equal': result[a] += (j-i)+(l-k)
    return result


def changed_paths(repo, sha, parent):
    args = ['diff-tree','-r','--no-commit-id','--name-status','-z','-M']
    args += [parent,sha] if parent else ['--root',sha]
    data = git_run(repo,*args).split(b'\0')
    pairs=[]; i=0
    while i < len(data)-1:
        status=data[i]; i+=1
        name=data[i].decode('utf-8','surrogateescape'); i+=1
        if status.startswith((b'R',b'C')):
            new=data[i].decode('utf-8','surrogateescape'); i+=1
            old=name if status.startswith(b'R') else None
        else:
            old=None if status.startswith(b'A') else name
            new=None if status.startswith(b'D') else name
        old=old if old and candidate(old) else None
        new=new if new and candidate(new) else None
        if old or new: pairs.append((old,new))
    return pairs


def scan_repo(repo, commit_shas):
    head = git_run(repo,'rev-parse','HEAD').decode().strip()
    base, recent = Counter(), Counter()
    paths = tracked_paths(repo,head)
    allowed = allowed_paths(repo,head,paths)
    for path in sorted(allowed):
        lang, lines = read_source(repo,head,path,allowed)
        if lang and lines: base[lang] += len(lines)
    for sha in commit_shas:
        parents = git_run(repo,'rev-list','--parents','-n','1',sha).decode().split()[1:]
        if len(parents)>1: continue  # Avoid counting merged commits twice.
        parent=parents[0] if parents else None
        pairs=changed_paths(repo,sha,parent)
        before=allowed_paths(repo,parent,[a for a,b in pairs if a])
        after=allowed_paths(repo,sha,[b for a,b in pairs if b])
        for a,b in pairs:
            old=read_source(repo,parent,a,before) if a else (None,[])
            new=read_source(repo,sha,b,after) if b else (None,[])
            recent.update(change_counts(old,new))
    return base,recent


def collect_language_metrics(owned,user):
    """Use GitHub to identify the account's commits, Git to inspect source."""
    base, recent=Counter(),Counter()
    now=datetime.now(timezone.utc)
    since=(now-timedelta(days=ACTIVITY_DAYS)).isoformat()
    failures=[]
    with tempfile.TemporaryDirectory(prefix='studio-code-') as temp:
        for index,r in enumerate(owned):
            name=r['full_name']; branch=r['default_branch']; path=Path(temp)/str(index)
            try:
                # A bare, single-branch clone avoids executing repository code.
                # Full history is necessary for the parents of recent commits.
                git_run(temp,'clone','--bare','--single-branch','--no-tags','--quiet',
                        '--branch',branch,'https://github.com/'+name+'.git',str(path),timeout=240)
                head=git_run(path,'rev-parse','HEAD').decode().strip()
                shas=[]; page=1
                while True:
                    params=urllib.parse.urlencode(dict(sha=head,author=user,since=since,
                        until=now.isoformat(),per_page=100,page=page))
                    batch=github('/repos/'+name+'/commits?'+params)
                    shas.extend(c['sha'] for c in batch)
                    if len(batch)<100: break
                    page+=1
                b,a=scan_repo(path,dict.fromkeys(shas))
                base.update(b); recent.update(a)
                print(f'{name}: {sum(b.values())} source lines, {sum(a.values())} recent changed lines')
            except (OSError,subprocess.SubprocessError,ValueError,KeyError) as exc:
                print(f'Language metrics unavailable for {name}: {exc}',file=sys.stderr)
                failures.append(name)
    return base,recent,failures


def collect():
    user=os.getenv('GITHUB_REPOSITORY_OWNER', 'SeifLabib'); q=urllib.parse.quote(user,safe='')
    repos=[]; page=1
    while True:
        batch=github(f'/users/{q}/repos?type=owner&sort=pushed&per_page=100&page={page}')
        repos.extend(batch)
        if len(batch)<100: break
        page+=1
    repos=[r for r in repos if not r['private'] and r['name'].lower()!=user.lower()]
    owned=[r for r in repos if not r['fork']]
    langs, recent, metric_failures = collect_language_metrics(owned, user)
    commits=[]
    for r in repos[:20]:
        try:
            for c in github('/repos/'+r['full_name']+'/commits?author='+q+'&per_page=3'):
                commits.append((c['commit']['author']['date'],r['name'],c['commit']['message'].splitlines()[0]))
        except urllib.error.HTTPError as e:
            if e.code not in (404,409): raise
    commits.sort(reverse=True)
    calendar=None
    try:
        result=request('https://api.github.com/graphql',{'query':'query($u:String!){user(login:$u){contributionsCollection{contributionCalendar{totalContributions weeks{contributionDays{contributionCount weekday}}}}}}','variables':{'u':user}},github=True)
        calendar=result['data']['user']['contributionsCollection']['contributionCalendar']
    except (KeyError,TypeError,urllib.error.HTTPError) as e: print('Contribution calendar unavailable:',e)
    day=None; weather='WEATHER NOT CONFIGURED'; kind='unknown'
    city=(os.getenv('STUDIO_CITY') or 'Lausanne').strip(); lat=os.getenv('STUDIO_LAT') or '46.5197'; lon=os.getenv('STUDIO_LON') or '6.6323'
    tz=(os.getenv('STUDIO_TZ') or 'Europe/Zurich').strip()
    if tz:
        hour=datetime.now(ZoneInfo(tz)).hour; day=7<=hour<19
    if lat and lon:
        try:
            params=urllib.parse.urlencode({'latitude':lat,'longitude':lon,'current':'temperature_2m,weather_code,is_day','timezone':'auto'})
            w=request('https://api.open-meteo.com/v1/forecast?'+params)['current']; day=bool(w['is_day']); code=w['weather_code']
            kind='clear' if code==0 else 'cloud' if code<=3 else 'fog' if code in (45,48) else 'snow' if code in (71,73,75,77,85,86) else 'storm' if code>=95 else 'rain'
            weather=f'{city or "LOCAL"} / {w["temperature_2m"]:g} C / {kind.upper()}'
        except (OSError,KeyError,ValueError) as e: print('Weather unavailable:',e); weather='WEATHER UNAVAILABLE'
    return dict(demo=False, user=user, commits=[(r,m) for _,r,m in commits[:3]], langs=langs.most_common(), lang_total=sum(langs.values()), recent=recent.most_common(), recent_total=sum(recent.values()), metric_failures=metric_failures, total=calendar['totalContributions'] if calendar else None, weeks=[[d['contributionCount'] for d in sorted(w['contributionDays'],key=lambda d:d['weekday'])] if len(w['contributionDays'])==7 else [next((d['contributionCount'] for d in w['contributionDays'] if d['weekday']==i),None) for i in range(7)] for w in calendar['weeks']] if calendar else [], repos=len(owned), day=day, weather=weather, kind=kind)

def demo():
    rng=random.Random(9)
    weeks=[[rng.choice([0,0,0,1,2,4,7]) for _ in range(7)] for _ in range(53)]
    return dict(demo=True,user='EMBEDDED AI STUDIO',commits=[('audio-dsp','feat: add overlap-add STFT pipeline'),('edge-inference','perf: reduce inference buffer size'),('esp32-lab','fix: synchronize I2S DMA buffers')], langs=[('C++',54),('Python',28),('C',12),('MATLAB',6)],lang_total=100,recent=[('C++',65),('C',30),('Python',5)],recent_total=100,metric_failures=[],total=sum(map(sum,weeks)),weeks=weeks,repos=8,day=False,weather='DEMO CITY / 8 C / RAIN',kind='rain')

class SVG:
    def __init__(self,w,h): self.s=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img">']; self.w=w;self.h=h
    def add(self,x): self.s.append(x)
    def rect(self,x,y,w,h,c,extra=''): self.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{c}" {extra}/>')
    def line(self,x,y,x2,y2,c,sw=2,extra=''): self.add(f'<path d="M{x} {y}L{x2} {y2}" stroke="{c}" stroke-width="{sw}" fill="none" {extra}/>')
    def poly(self,p,c,extra=''): self.add(f'<polygon points="{p}" fill="{c}" {extra}/>')
    def text(self,x,y,t,size=12,c='#d7eadf',bold=False,extra=''):
        self.add(f'<text x="{x}" y="{y}" font-family="DejaVu Sans Mono, monospace" font-size="{size}" fill="{c}" font-weight="{700 if bold else 400}" {extra}>{escape(str(t))}</text>')
    def end(self):return '\n'.join(self.s+['</svg>'])

# DSP demonstration: a deterministic, periodic synthetic signal. No microphone,
# audio files, third-party packages, or measured device data are used.
DSP_FS = 2048
DSP_PERIOD = 4
DSP_NFFT = 128
DSP_HOP = 32
STFT_ANIMATION_SECONDS = 32  # 1/8 real-time
SCOPE_ANIMATION_SECONDS = 128  # 1/32 real-time, independent slow-motion view


def synthetic_signal():
    rng = random.Random(22)
    samples = []
    for n in range(DSP_FS * DSP_PERIOD):
        t = n / DSP_FS
        a = 2 * math.pi * t / DSP_PERIOD
        # AM fundamental, pulsed harmonic, and a sinusoidal FM chirp.
        fundamental = (.26 + .16 * math.sin(a)) * math.sin(2 * math.pi * 64 * t)
        harmonic = .15 * (.5 + .5 * math.cos(2*a)) * math.sin(2 * math.pi * 128 * t)
        chirp = .20 * math.sin(2 * math.pi * 320 * t - 112 * DSP_PERIOD * math.cos(a))
        samples.append(fundamental + harmonic + chirp + .012 * rng.uniform(-1, 1))
    return samples


def stft_db(samples):
    """Periodic, causal Hann-window STFT, one-sided peak amplitude in dBFS."""
    nfft, hop = DSP_NFFT, DSP_HOP
    hann = [.5 - .5 * math.cos(2 * math.pi * n / nfft) for n in range(nfft)]
    # Show 0–512 Hz, inclusive. A direct DFT is small enough for this demo.
    bins = 512 * nfft // DSP_FS + 1
    kernels = [[complex(math.cos(-2*math.pi*k*n/nfft), math.sin(-2*math.pi*k*n/nfft)) * hann[n]
                for n in range(nfft)] for k in range(bins)]
    gain = sum(hann)
    frames = []
    for end in range(hop, len(samples)+1, hop):
        frame = [samples[(end-nfft+n) % len(samples)] for n in range(nfft)]
        levels = []
        for k, kernel in enumerate(kernels):
            amp = abs(sum(v*w for v,w in zip(frame,kernel))) / gain
            if k != 0 and k != nfft//2:
                amp *= 2
            levels.append(20 * math.log10(max(amp, 1e-8)))
        frames.append(levels)
    return frames


def scrolling_group(s, name, x, y, w, h, period_px, animation_seconds):
    # Local clipping with a separately configurable display time base.
    # Both displays use the same source signal, but different playback speeds.
    s.add(f'<defs><clipPath id="{name}-clip"><rect width="{w}" height="{h}"/></clipPath></defs>')
    s.add(f'<style>@keyframes {name}-scroll{{from{{transform:translateX(0px)}}to{{transform:translateX(-{period_px}px)}}}} .{name}-scroll{{animation:{name}-scroll {animation_seconds}s linear infinite}} @media(prefers-reduced-motion:reduce){{.{name}-scroll{{animation:none!important}}}}</style>')
    s.add(f'<g transform="translate({x} {y})"><g clip-path="url(#{name}-clip)"><g class="{name}-scroll">')


def draw_scope(s, samples):
    R,T,L = s.rect,s.text,s.line
    R(37,228,224,102,'#14232a'); R(41,232,216,94,'#526d6c'); R(46,237,206,84,'#10262b')
    T(51,248,'OSCILLOSCOPE / SYNTH',9,'#bde5c4',True)
    x,y,w,h = 51,253,196,49
    R(x,y,w,h,'#0c2025')
    for i in range(9): L(x+i*w/8,y,x+i*w/8,y+h,'#294449',.55)
    for i in range(5): L(x,y+i*h/4,x+w,y+i*h/4,'#294449',.55)
    L(x,y+h/2,x+w,y+h/2,'#486561',.7)
    history = DSP_FS//8  # 125 ms
    period_px = w*len(samples)/history
    scrolling_group(s,'scope',x,y,w,h,period_px,SCOPE_ANIMATION_SECONDS)
    # Include the history before t=0, then exactly one complete loop.
    points = ' '.join(f'{i*w/history:.2f},{h/2-samples[(i-history)%len(samples)]*(h/2-2):.2f}'
                      for i in range(len(samples)+history+1))
    s.add(f'<polyline points="{points}" fill="none" stroke="#a1eaa9" stroke-width="1.05" stroke-linejoin="round"/>')
    s.add('</g></g></g>')
    T(51,315,'125 ms / 1:32 SPEED',9,'#a9c8c0'); R(240,308,5,5,'#83d4a0','class="led"')


def draw_spectrogram(s, frames):
    R,T = s.rect,s.text
    R(650,359,228,88,'#14232a'); R(654,363,220,80,'#526d6c'); R(659,367,210,72,'#101f2b')
    T(664,377,'STFT / SYNTH',9,'#bde5c4',True)
    T(864,377,'2 s',8,'#a9c8c0',False,'text-anchor="end"')
    x,y,w,h = 688,382,175,44
    palette = ['#142438','#253951','#315b70','#34878a','#70b47f','#c4cf76','#f3c477']
    R(x,y,w,h,palette[0])
    history = 2*DSP_FS//DSP_HOP
    period_px = w*len(frames)/history
    cw, ch = w/history, h/len(frames[0])
    scrolling_group(s,'stft',x,y,w,h,period_px,STFT_ANIMATION_SECONDS)
    # Adjacent cells with equal color become one SVG path segment. A fixed
    # -65 to 0 dBFS palette makes changing levels meaningful across time.
    paths = [[] for _ in palette]
    for k in range(len(frames[0])):
        row = len(frames[0])-1-k
        colors = [min(6,max(0,int((frames[(i-history)%len(frames)][k]+65)*7/65)))
                  for i in range(len(frames)+history)]
        start = 0
        for stop in range(1,len(colors)+1):
            if stop==len(colors) or colors[stop]!=colors[start]:
                level=colors[start]
                if level:
                    # Absolute endpoints avoid cumulative rounding gaps.
                    a,b=start*cw,stop*cw
                    top,bottom=row*ch,(row+1)*ch
                    paths[level].append(f'M{a:.3f} {top:.3f}H{b:.3f}V{bottom:.3f}H{a:.3f}Z')
                start=stop
    for color,segments in zip(palette,paths):
        if segments: s.add(f'<path fill="{color}" d="{"".join(segments)}" shape-rendering="crispEdges"/>')
    s.add('</g></g></g>')
    T(685,388,'512',7,'#a9c8c0',False,'text-anchor="end"')
    T(685,406,'256',7,'#a9c8c0',False,'text-anchor="end"')
    T(685,425,'0 Hz',7,'#a9c8c0',False,'text-anchor="end"')
    T(664,436,'-65',7,'#a9c8c0')
    for i,color in enumerate(palette): R(682+i*10,430,10,6,color)
    T(756,436,'0 dBFS',7,'#a9c8c0'); T(864,436,'HANN 128',7,'#a9c8c0',False,'text-anchor="end"')


def draw_cat(s):
    """Pixel-art kitten playing with a ball; CSS animation, no external assets."""
    R = s.rect
    s.add("""<style>
.cat-move{animation:cat-play 14s linear infinite}
.cat-tail{transform-origin:11px 17px;animation:cat-tail 1.2s steps(4,end) infinite alternate}
.cat-paw{animation:cat-paw 14s linear infinite}
.cat-ball{animation:cat-ball 14s linear infinite}
.cat-blink{animation:cat-blink 5s steps(1,end) infinite}
@keyframes cat-play{0%,8%{transform:translate(0px,0px)}24%{transform:translate(22px,0px)}32%{transform:translate(36px,-6px)}36%{transform:translate(47px,0px)}50%,61%{transform:translate(47px,0px)}72%{transform:translate(26px,0px)}90%,100%{transform:translate(0px,0px)}}
@keyframes cat-tail{from{transform:rotate(-10deg)}to{transform:rotate(15deg)}}
@keyframes cat-paw{0%,32%,44%,55%,100%{transform:translate(0px,0px)}36%,39%,50%{transform:translate(6px,-3px)}}
@keyframes cat-ball{0%,36%{transform:translateX(0px)}45%,62%{transform:translateX(24px)}88%,100%{transform:translateX(0px)}}
@keyframes cat-blink{0%,92%,100%{opacity:1}95%{opacity:0}}
@media(prefers-reduced-motion:reduce){.cat-move,.cat-tail,.cat-paw,.cat-ball,.cat-blink{animation:none!important}}
</style>""")
    # Clear floor between drawers and chair. All moving parts stay within it.
    s.add('<g transform="translate(248 428)"><g class="cat-move" shape-rendering="crispEdges">')
    R(5,31,52,3,'#14252b')
    # Tail, outlined and striped.
    s.add('<g class="cat-tail">')
    s.poly('15,18 9,18 9,13 4,13 4,4 0,4 0,0 8,0 8,9 13,9 13,13 19,13 19,21 15,21','#624b3b')
    s.poly('15,16 11,16 11,11 6,11 6,2 2,2 2,5 4,5 4,12 9,12 9,18 15,18','#c68b51')
    R(4,5,4,3,'#e1b16d');R(10,13,5,3,'#96643e')
    s.add('</g>')
    # Body, feet, and tabby stripes.
    s.poly('11,15 16,11 34,11 40,15 40,26 35,29 14,29 9,25 9,19','#624b3b')
    s.poly('13,16 18,13 33,13 38,17 38,25 33,27 15,27 11,23 11,19','#c68b51')
    R(17,13,3,7,'#96643e');R(25,13,3,8,'#96643e');R(13,24,18,3,'#e4b982')
    R(13,26,6,5,'#624b3b');R(14,27,5,4,'#e4b982');R(28,26,7,5,'#624b3b');R(29,27,6,4,'#e4b982')
    # Head, triangular ears, muzzle and whiskers.
    s.poly('31,9 31,1 35,1 41,7 48,7 53,1 57,1 57,22 53,26 36,26 30,21 30,12','#624b3b')
    s.poly('33,10 33,4 35,4 40,9 49,9 54,4 55,4 55,21 51,24 37,24 32,20 32,12','#d39a5a')
    R(34,5,2,4,'#da9b88');R(52,5,2,4,'#da9b88');R(43,9,3,5,'#96643e');R(47,9,2,3,'#96643e')
    R(37,15,3,3,'#624b3b');R(50,15,3,3,'#624b3b')
    R(37,15,3,2,'#d7e4a2','class="cat-blink"');R(50,15,3,2,'#d7e4a2','class="cat-blink"')
    R(40,19,11,5,'#efc991');R(44,19,3,2,'#9c655a');R(45,21,1,2,'#624b3b');R(32,19,5,1,'#ead5ad');R(53,19,5,1,'#ead5ad')
    # The forward paw extends to tap the ball.
    s.add('<g class="cat-paw">');R(36,25,12,6,'#624b3b');R(37,26,10,4,'#e4b982');s.add('</g>')
    s.add('</g></g>')
    s.add('<g transform="translate(354 453)"><g class="cat-ball" shape-rendering="crispEdges">')
    R(0,8,11,2,'#14252b');s.poly('3,0 8,0 11,3 11,7 8,10 3,10 0,7 0,3','#567b84');R(2,2,7,5,'#8bbfc0');R(3,2,3,2,'#d2e7d7');R(6,5,3,3,'#6d9ba2')
    s.add('</g></g>')


def render(d, character=False):
    s=SVG(960,530); R=s.rect; T=s.text; L=s.line; P=s.poly
    s.add('<title>Living embedded AI studio: commit terminal, DSP scope, contribution calendar and weather</title>')
    s.add('<style>.led{animation:blink 2s steps(1,end) infinite}.rain{animation:fall 1.2s linear infinite}.wave{stroke-dasharray:14 5;animation:flow 1.3s linear infinite}.cursor{animation:blink 1s steps(1,end) infinite}.fan{animation:blink .8s steps(1,end) infinite}.bob{animation:bob 2.1s ease-in-out infinite;transform-origin:480px 392px}.armL{animation:typeL .7s ease-in-out infinite alternate;transform-origin:452px 388px}.armR{animation:typeR .55s ease-in-out infinite alternate;transform-origin:510px 388px}@keyframes blink{0%,100%{opacity:1}50%{opacity:.25}}@keyframes fall{from{transform:translateY(-12px)}to{transform:translateY(20px)}}@keyframes flow{to{stroke-dashoffset:-38}}@keyframes bob{0%,100%{transform:translateY(0)}50%{transform:translateY(-1.5px)}}@keyframes typeL{0%{transform:rotate(0deg)}100%{transform:rotate(-5deg)}}@keyframes typeR{0%{transform:rotate(0deg)}100%{transform:rotate(4deg)}}@media(prefers-reduced-motion:reduce){*{animation:none!important}}</style>')
    R(0,0,960,530,'#101820'); R(12,12,936,506,'#22313a');R(16,16,928,498,'#15232b');
    R(20,20,920,53,'#101b23');R(20,70,920,3,'#344c53');R(32,34,8,8,'#8fdfac','class="led"');T(48,44,'EMBEDDED AI // STUDIO',22,'#e1eadb',True);T(49,61,'SIGNAL PROCESSING  /  EDGE INTELLIGENCE  /  SYSTEMS',10,'#819e9b');
    T(926,43,'DESIGN PREVIEW' if d['demo'] else '@'+d['user'],12,'#e5b66e',True,'text-anchor="end"');T(926,61,'AWAITING FIRST REFRESH' if d.get('pending') else 'SAMPLE DATA' if d['demo'] else 'PUBLIC GITHUB SNAPSHOT',10,'#819e9b',False,'text-anchor="end"')
    # Wall and floor
    R(20,73,920,335,'#253840');R(20,408,920,61,'#192a32');R(20,405,920,5,'#43545a');
    for x in range(20,941,92): L(x,74,x,405,'#293e46',1)
    for y in range(88,405,35): L(20,y,940,y,'#293e46',1)
    for y in [428,450,467]: L(20,y,940,y,'#2c4148',1)
    for x in range(0,960,110): L(480+(x-480)*.76,408,x,469,'#2c4148',1)
    # window frame, scene clipped; compact window makes room for a readable scope
    s.add('<g transform="translate(0 89) scale(1 .69) translate(0 -89)">')
    R(37,89,224,170,'#14232a');R(43,95,212,158,'#527276');R(49,101,200,146,'#0c202f' if d['day'] is not True else '#6b9caa');
    s.add('<defs><clipPath id="window"><rect x="49" y="101" width="200" height="146"/></clipPath></defs><g clip-path="url(#window)">')
    if d['day'] is True: R(181,113,26,26,'#f1d18a');R(175,119,38,14,'#f1d18a')
    elif d['day'] is False:
        R(183,111,25,25,'#e0dfb4');R(194,108,20,20,'#0c202f')
        for x,y in [(65,115),(107,124),(154,109),(225,131),(88,142)]: R(x,y,2,2,'#96bfc4')
    P('49,207 87,153 104,170 128,143 176,201 205,161 249,213 249,247 49,247','#314b5a');P('49,220 92,179 122,210 155,175 206,226 249,192 249,247 49,247','#274550');
    for x,y,h in [(59,213,34),(81,220,27),(108,207,40),(146,224,23),(169,215,32),(211,207,40),(230,222,25)]:
        R(x,y,17,h,'#192f3d');R(x+4,y+5,3,5,'#bca86b');R(x+10,y+15,3,4,'#789b9a')
    if d['kind'] in ('rain','storm','snow'):
        s.add('<g class="rain">')
        for i in range(28):
            x=51+(i*37)%197;y=102+(i*23)%145
            if d['kind']=='snow':R(x,y,3,3,'#c9e1e1')
            else:L(x,y,x-4,y+12,'#709dac',1)
        s.add('</g>')
    if d['kind'] in ('cloud','fog','storm'):
        for x,y in [(54,125),(128,142),(198,116)]:R(x,y,53,8,'#6f8991');R(x+8,y-5,33,5,'#6f8991')
    s.add('</g>');R(145,101,7,146,'#527276');R(49,171,200,5,'#527276');R(35,253,228,7,'#809b95');
    s.add('</g>')
    R(37,205,224,18,'#14232a');T(45,217,d['weather'][:34],10,'#b7d9d6');
    # shelf with books, plant
    R(285,87,377,6,'#718581');R(290,93,367,4,'#15252c');
    for x,w,h,c in [(300,12,20,'#a56d54'),(314,10,25,'#698e87'),(326,15,18,'#d4a765'),(343,9,23,'#8b8295')]:R(x,87-h,w,h,c)
    R(622,72,18,15,'#a56d54');R(629,58,4,14,'#6baf84');R(620,60,8,5,'#6baf84');R(633,55,9,6,'#85c99b')
    # central monitor
    R(275,102,390,177,'#132129');R(281,108,378,165,'#607a7b');R(287,114,366,153,'#101d25');R(294,120,352,21,'#243b3d');T(302,134,'GIT LOG -- RECENT COMMITS',12,'#a8e2af',True);R(631,127,6,6,'#8ee4a7','class="led"');
    if not d['commits']:T(303,167,'Awaiting first refresh' if d.get('pending') else 'No matching public commits found.',11,'#819e9b')
    for i,(repo,msg) in enumerate(d['commits']):
        yy=157+i*32;T(303,yy,'> '+repo[:42],10,'#e5b66e');T(314,yy+14,msg[:43]+('…' if len(msg)>43 else ''),12,'#bde5c4')
    T(303,257,'$ ',12,'#7ecfa3');R(321,247,7,11,'#7ecfa3','class="cursor"');R(450,279,40,21,'#526c70');R(424,299,92,6,'#79918e')
    # secondary monitor
    R(679,91,246,204,'#132129');R(685,97,234,192,'#587376');R(691,103,222,180,'#11212a');T(700,119,'GITHUB ACTIVITY',12,'#bde5c4',True)
    palette=['#22383f','#30584e','#477b62','#6bae7d','#a8e4a0']
    if not d['weeks']:T(700,152,'Calendar unavailable',11,'#819e9b')
    for i,week in enumerate(d['weeks'][-53:]):
        for j,v in enumerate(week):
            if v is None:continue
            level=0 if v==0 else 1 if v<=2 else 2 if v<=4 else 3 if v<=7 else 4
            R(700+i*3.85,129+j*5,3.2,4.1,palette[level])
    T(700,174,f'{d["total"] if d["total"] is not None else "N/A"} contributions / 1 year',9,'#a2b9b4')
    L(700,181,903,181,'#365158',1)
    # Two compact, independent language distributions on the same monitor.
    colors={'C':'#a5a5a5','C++':'#db9aaa','C/C++ hdr':'#a8a2ce','Python':'#6bae9c',
            'MATLAB':'#ddb478','Assembly':'#e2a66e','CMake':'#7eb6c5'}
    def distribution(y, title, values, total, max_categories=None):
        T(700,y,title,10,'#bde5c4',True)
        R(700,y+5,200,5,'#394d54')
        if not total:
            msg = 'Awaiting refresh' if d.get('pending') else 'Unavailable' if d.get('metric_failures') else 'No counted lines'
            T(700,y+23,msg,9,'#819e9b')
            return
        entries=values[:5] if max_categories is None else values[:max_categories]
        remainder=total-sum(v for _,v in entries)
        if remainder:
            if max_categories is not None:
                # Reserve the final legend slot for the remaining languages.
                entries=entries[:max_categories-1]
                remainder=total-sum(v for _,v in entries)
            entries=entries+[('Other',remainder)]
        xx=700
        for i,(lang,v) in enumerate(entries):
            col=colors.get(lang,'#657d99' if lang!='Other' else '#53676e')
            width=200*v/total; R(xx,y+5,width,5,col); xx+=width
            lx=700+(i%2)*103; ly=y+18+(i//2)*10
            R(lx,ly-7,5,5,col)
            pct=v/total*100
            label=f'{pct:.1f}%' if pct>=.1 else '<0.1%'
            T(lx+8,ly,f'{lang[:10]} {label}',8.5,'#b7cbc6')
    distribution(193,'CODEBASE / SOURCE LINES',d['langs'],d['lang_total'])
    L(700,234,903,234,'#365158',.7)
    distribution(242,'RECENT / 30D LINES CHANGED',d.get('recent',[]),d.get('recent_total',0), max_categories=4)
    R(781,295,36,13,'#526c70');R(759,307,80,5,'#79918e')
    # desk and legs
    R(35,331,890,13,'#a38462');R(35,344,890,10,'#624f40');R(48,354,21,94,'#3e4e50');R(891,354,21,94,'#3e4e50');R(64,354,6,94,'#72807b');R(891,354,6,94,'#72807b');
    # Shared synthetic signal, independent visual playback speeds.
    samples = synthetic_signal()
    draw_scope(s, samples)
    # audio speaker
    for x in [279,641]:
        R(x,289,28,42,'#14232a');R(x+4,294,20,32,'#3d565a');R(x+8,299,12,12,'#14232a');R(x+10,301,8,8,'#6b8380');R(x+9,316,10,6,'#14232a')
    # keyboard and mouse
    P('367,310 548,310 558,328 358,328','#607b7b');R(369,313,179,11,'#14252c')
    for x in range(373,544,10):
        R(x,315,7,3,'#96aaa1');R(x,320,7,3,'#79958d')
    R(564,313,18,15,'#788e85');L(573,313,573,319,'#233a3c',1)
    # circuit board and wires
    R(700,314,73,15,'#47775e');R(716,317,23,9,'#162c31');R(745,317,10,9,'#b4a47b');R(762,319,4,4,'#b9ed93','class="led"');
    for x in range(703,773,5):R(x,314,2,2,'#d4c193');R(x,327,2,2,'#d4c193')
    s.add('<path d="M700 321H686V301H668" stroke="#e1ad70" stroke-width="2" fill="none"/>');R(790,315,43,14,'#496e70');R(800,318,20,8,'#1b3038');R(825,319,4,4,'#e6a977','class="led"');
    # soldering iron + mug
    R(850,317,32,5,'#26343b');R(878,317,16,5,'#a9bcb4');R(846,314,9,11,'#ce9365');R(319,311,17,18,'#b87c5b');R(336,315,5,9,'#b87c5b');R(338,317,3,5,'#253840');R(322,310,11,3,'#e4b987');
    # workstation drawers and lab labels
    R(75,359,157,82,'#233b43');R(80,363,147,73,'#50676a');
    for y in [367,390,413]:R(84,y,139,19,'#354e55');R(142,y+4,23,3,'#a7b9a9')
    draw_spectrogram(s, stft_db(samples))
    T(650,355,'DSP + ML WORKBENCH',8,'#d0d9ca')
    # empty stool / optional engineer
    R(430,398,93,12,'#57757a');R(437,410,7,39,'#40585e');R(510,410,7,39,'#40585e');L(444,438,510,438,'#40585e',5)
    if character:
        # seated engineer seen from behind, with slight typing/bobbing animation
        s.add('<g class="bob">')
        R(461,346,33,28,'#b68d70');R(456,343,43,17,'#242f36');R(460,338,34,12,'#242f36');R(463,374,30,7,'#99745e');
        R(454,380,50,22,'#627f7a');
        s.add('<g class="armL">')
        R(443,385,13,23,'#627f7a');R(444,404,11,6,'#566f6a')
        s.add('</g>')
        s.add('<g class="armR">')
        R(503,384,13,21,'#627f7a');R(503,402,11,6,'#566f6a')
        s.add('</g>')
        R(452,401,53,11,'#3b555a');R(451,412,17,17,'#263842');R(488,412,17,17,'#263842');R(449,426,22,6,'#192831');R(486,426,22,6,'#192831')
        s.add('</g>')
    draw_cat(s)
    # footer stats
    R(20,469,920,45,'#101b23');R(20,469,920,2,'#53686a');
    T(38,486,'PUBLIC ORIGINAL REPOS',10,'#789994');T(38,505,str(d['repos']),17,'#d2e7c9',True)
    if d.get('metric_failures'):
        T(480,492,f'LANGUAGE SCAN PARTIAL / {len(d["metric_failures"])} REPOS SKIPPED',9,'#e5b66e',True,'text-anchor="middle"')
    T(923,487,'REFRESH / EVERY 5H',10,'#e2b16c',True,'text-anchor="end"');T(923,504,'WEATHER: OPEN-METEO',9,'#789994',False,'text-anchor="end"')
    return s.end()

def pending():
    return dict(demo=False,pending=True,user='SeifLabib',commits=[],langs=[],lang_total=0,recent=[],recent_total=0,metric_failures=[],total=None,weeks=[],repos='—',day=None,weather='LAUSANNE / AWAITING DATA',kind='unknown')

if __name__=='__main__':
    data=demo() if '--demo' in sys.argv else pending() if '--pending' in sys.argv else collect()
    (ASSETS/'studio.svg').write_text(render(data,True),encoding='utf-8')
