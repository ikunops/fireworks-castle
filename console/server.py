#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""焰火幻城 · 独立管理台后端（Python 3.6+ 标准库，无第三方依赖）
- GET  /                 管理台页面
- /api/login|logout|session|config|versions|restore|reset|password
- 发布写入 /var/www/fireworks/fireworks-config.json（公开页只读拉取），并保留版本备份
"""
import os, sys, json, time, hmac, hashlib, threading, base64, copy, re, traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

BASE = '/opt/fireworks-admin'
WWW_CONFIG = '/var/www/fireworks/fireworks-config.json'
DEFAULT_PATH = os.path.join(BASE, 'default-config.json')
AUTH_PATH = os.path.join(BASE, 'auth.json')
SECRET_PATH = os.path.join(BASE, 'secret.key')
VERSIONS_DIR = os.path.join(BASE, 'versions')
ADMIN_HTML = os.path.join(BASE, 'admin.html')
HOST = '0.0.0.0'
PORT = 18084
COOKIE = 'fwadm'
SESSION_TTL = 12 * 3600
MAX_BODY = 300 * 1024
LOCK = threading.RLock()
LOGIN_FAILS = {}
MAX_VERSIONS = 40
# 画面/氛围全局参数（倍率，1.0 = 默认画面）：key, min, max, default
LOOK_FIELDS_RNG = (
    ('exposure', 0.6, 1.6, 1.0),
    ('contrast', 0.0, 2.0, 1.0),
    ('saturation', 0.0, 1.6, 1.0),
    ('bloom', 0.0, 2.0, 1.0),
    ('bloomThreshold', 0.6, 1.8, 1.0),
    ('smoke', 0.0, 2.0, 1.0),
    ('fog', 0.0, 2.0, 1.0),
)

with open(DEFAULT_PATH, 'r', encoding='utf-8') as _f:
    DEFAULT_CFG = json.load(_f)
with open(SECRET_PATH, 'rb') as _f:
    SECRET = _f.read().strip()


# ------------------------------------------------------------------ helpers
def clamp_num(v, lo, hi, default):
    try:
        x = float(v)
    except Exception:
        return default
    if x != x:  # NaN
        return default
    return max(lo, min(hi, x))

def rnd(v, nd=4):
    return round(float(v), nd)

def as_bool(v, default):
    return bool(v) if isinstance(v, bool) else default

def as_str(v, default, maxlen=200):
    if not isinstance(v, str):
        return default
    s = v.strip()
    return s[:maxlen] if s else default

def norm_pair(v, lo, hi, default):
    if not isinstance(v, (list, tuple)) or len(v) < 2:
        return list(default)
    a = clamp_num(v[0], lo, hi, default[0])
    b = clamp_num(v[1], lo, hi, default[1])
    return [rnd(a), rnd(b)]

def norm_vec3(v, lo, hi, default):
    if not isinstance(v, (list, tuple)) or len(v) < 3:
        return list(default)
    return [rnd(clamp_num(v[i], lo, hi, default[i])) for i in range(3)]

def norm_times(v, default, maxn=80, hi=30.0):
    if not isinstance(v, list):
        return list(default)
    out = []
    for t in v[:maxn]:
        try:
            x = float(t)
        except Exception:
            continue
        if x == x and 0 <= x <= hi:
            out.append(rnd(x, 3))
    out.sort()
    return out


# 文字烟花燃放方式（与网页 / 管理台保持一致）：
# volley = 一轮齐放（默认）：整行约0.9s内先后炸开，停留约12s；custom = 逐字自调：按 gap 依次炸开，停留约8.4s
TEXT_VOLLEY_SPAN = 0.9
TEXT_LINE_GAP = 0.46
CUSTOM_MODE_VALUES = ('custom', 'sequence', 'manual', 'free', '逐字', '逐字自调', '自调')
VALID_MODE_VALUES = ('volley',) + CUSTOM_MODE_VALUES

# 运镜预设与月亮位置（与网页 / 管理台保持一致）；默认 forwardTurn = 前行穿云 · 调头回望
CAMERA_MODES = ('forwardTurn', 'pullback', 'lowFlyUp', 'spiral', 'dive')
CAMERA_ALIASES = {'pullBack': 'pullback', 'orbitBack': 'pullback', 'retreat': 'pullback'}


def norm_camera_mode(v):
    s = str(v or '').strip()
    s = CAMERA_ALIASES.get(s, s)
    return s if s in CAMERA_MODES else 'forwardTurn'


# 场景模式（与网页 fwSceneMode / 管理台 normSceneMode 一致）；默认 castle = 原版魔幻城堡
SCENE_MODES = ('castle', 'guiyang', 'alpine', 'manor')
SCENE_ALIASES = {
    'whitehouse': 'guiyang', 'bai': 'guiyang', 'bai_gong': 'guiyang', 'bai gong': 'guiyang', 'guizhou': 'guiyang',
    'europe': 'alpine', 'european': 'alpine', 'neuschwanstein': 'alpine',
    'french': 'manor', 'chateau': 'manor',
}


def norm_scene_mode(v):
    s = str(v or '').strip()
    low = s.lower()
    s = SCENE_ALIASES.get(s, SCENE_ALIASES.get(low, low))
    if '白宫' in s or '贵阳' in s:
        return 'guiyang'
    if '古堡' in s or '欧陆' in s:
        return 'alpine'
    if '庄园' in s or '法式' in s:
        return 'manor'
    return s if s in SCENE_MODES else 'castle'


def norm_line_mode(ln):
    if not isinstance(ln, dict):
        return 'volley'
    s = str(ln.get('mode') or '').strip().lower()
    return 'custom' if s in CUSTOM_MODE_VALUES else 'volley'


def line_char_count(ln):
    return len(str((ln or {}).get('text') or ''))


def line_burst_span(ln):
    n = line_char_count(ln)
    if n <= 1:
        return 0.0
    if norm_line_mode(ln) == 'volley':
        return TEXT_VOLLEY_SPAN
    return (n - 1) * float(ln.get('gap') or 0.4)


def reflow_text_starts(lines):
    """按当前起始秒顺序把启用文字行排紧凑：齐放按0.9s跨度、逐字按(n-1)*gap算上一行占用时长。"""
    active = [i for i, ln in enumerate(lines) if ln.get('enabled', True) is not False and line_char_count(ln) > 0]
    if not active:
        return
    order = sorted(active, key=lambda i: (float(lines[i].get('start') or 0), i))
    bases = []
    for i in active:
        try:
            bases.append(float(lines[i].get('start') or 0))
        except Exception:
            pass
    try:
        cur = float(lines[order[0]].get('start') or 0)
    except Exception:
        cur = 0.0
    if bases:
        cur = min(bases)
    cur = max(0.0, min(60.0, cur))
    lines[order[0]]['start'] = round(cur, 2)
    for k in range(1, len(order)):
        prev = lines[order[k - 1]]
        cur = min(60.0, cur + line_burst_span(prev) + TEXT_LINE_GAP)
        lines[order[k]]['start'] = round(cur, 2)


def norm_line(ln, i):
    defs = DEFAULT_CFG['text']['lines']
    base = copy.deepcopy(defs[min(i, len(defs) - 1)])
    if not isinstance(ln, dict):
        return base
    base['id'] = as_str(ln.get('id'), base['id'], 24)
    if not re.match(r'^[A-Za-z0-9_-]+$', base['id']):
        base['id'] = 'line%d' % (i + 1)
    base['enabled'] = as_bool(ln.get('enabled'), True)
    txt = as_str(ln.get('text'), base['text'], 24)
    base['text'] = txt if txt else base['text']
    base['x'] = rnd(clamp_num(ln.get('x'), -260, 260, base['x']))
    base['y'] = rnd(clamp_num(ln.get('y'), 20, 330, base['y']))
    base['z'] = rnd(clamp_num(ln.get('z'), -220, 100, base['z']))
    base['width'] = rnd(clamp_num(ln.get('width'), 30, 640, base['width']))
    base['height'] = rnd(clamp_num(ln.get('height'), 14, 260, base['height']))
    base['start'] = rnd(clamp_num(ln.get('start'), 0, 60, base['start']), 3)
    base['mode'] = norm_line_mode(ln)
    base['gap'] = rnd(clamp_num(ln.get('gap'), 0.08, 1.5, base['gap']), 3)
    base['rise'] = rnd(clamp_num(ln.get('rise'), 0.5, 3.0, base['rise']), 3)
    base['font'] = as_str(ln.get('font'), base['font'], 200)
    base['strokeW'] = rnd(clamp_num(ln.get('strokeW'), 0, 24, base['strokeW']))
    base['step'] = int(round(clamp_num(ln.get('step'), 1, 8, base['step'])))
    base['sizeLo'] = rnd(clamp_num(ln.get('sizeLo'), 0.1, 4, base['sizeLo']), 3)
    base['sizeHi'] = rnd(clamp_num(ln.get('sizeHi'), 0.1, 6, base['sizeHi']), 3)
    if base['sizeHi'] < base['sizeLo']:
        base['sizeLo'], base['sizeHi'] = base['sizeHi'], base['sizeLo']
    # colors: per-char HDR rgb array
    cols = ln.get('colors')
    if isinstance(cols, list) and cols:
        out = []
        for c in cols[:10]:
            if isinstance(c, (list, tuple)) and len(c) >= 3:
                out.append([rnd(clamp_num(c[k], 0, 15, 1.0), 3) for k in range(3)])
        if out:
            base['colors'] = out
    # rockets: [x, z] pairs
    rks = ln.get('rockets')
    if isinstance(rks, list) and rks:
        out = []
        for p in rks[:10]:
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                out.append([rnd(clamp_num(p[0], -260, 260, 0)), rnd(clamp_num(p[1], -60, 180, 40))])
        if out:
            base['rockets'] = out
    base['heartScale'] = rnd(clamp_num(ln.get('heartScale'), 0.05, 1.2, base['heartScale']), 3)
    base['rs'] = int(round(clamp_num(ln.get('rs'), 8, 80, base['rs'])))
    base['ghostsHead'] = int(round(clamp_num(ln.get('ghostsHead'), 1, 20, base['ghostsHead'])))
    base['jX'] = rnd(clamp_num(ln.get('jX'), 0, 8, base['jX']), 3)
    base['jZ'] = rnd(clamp_num(ln.get('jZ'), 0, 8, base['jZ']), 3)
    base['jT'] = rnd(clamp_num(ln.get('jT'), 0, 2, base['jT']), 3)
    base['jV'] = rnd(clamp_num(ln.get('jV'), 0, 5, base['jV']), 3)
    base['trailVy'] = norm_pair(ln.get('trailVy'), -8, 2, base['trailVy'])
    base['sparkHeadLife'] = rnd(clamp_num(ln.get('sparkHeadLife'), 0.03, 1.2, base['sparkHeadLife']), 3)
    base['sparkHeadSize'] = rnd(clamp_num(ln.get('sparkHeadSize'), 0.3, 6, base['sparkHeadSize']), 3)
    base['trailLife'] = norm_pair(ln.get('trailLife'), 0.05, 2.5, base['trailLife'])
    base['trailSize'] = norm_pair(ln.get('trailSize'), 0.2, 4, base['trailSize'])
    base['rocketHead'] = norm_vec3(ln.get('rocketHead'), 0, 20, base['rocketHead'])
    base['rocketTrail'] = norm_vec3(ln.get('rocketTrail'), 0, 20, base['rocketTrail'])
    base['shellDeath'] = rnd(clamp_num(ln.get('shellDeath'), 0.2, 2.5, base['shellDeath']), 3)
    base['narrowSx'] = rnd(clamp_num(ln.get('narrowSx'), 0.3, 1.2, base['narrowSx']), 3)
    base['narrowDx'] = rnd(clamp_num(ln.get('narrowDx'), -100, 100, base['narrowDx']))
    base['padX'] = rnd(clamp_num(ln.get('padX'), 0, 80, base['padX']))
    base['padY'] = rnd(clamp_num(ln.get('padY'), 0, 80, base['padY']))
    return base


def normalize_config(raw):
    C = copy.deepcopy(DEFAULT_CFG)
    if not isinstance(raw, dict):
        # 默认配置本身也补齐 camera/moon，保证 /api/config 返回结构稳定
        if not isinstance(C.get('camera'), dict):
            C['camera'] = {'mode': 'forwardTurn'}
        if not isinstance(C.get('scene'), dict):
            C['scene'] = {'mode': 'castle'}
        if not isinstance(C.get('moon'), dict):
            C['moon'] = {'autoAvoid': True, 'x': -430, 'y': 468}
        if not isinstance(C.get('look'), dict):
            C['look'] = {k: dv for k, lo, hi, dv in LOOK_FIELDS_RNG}
        else:
            dl = dict(C['look'])
            C['look'] = {k: rnd(clamp_num(dl.get(k), lo, hi, dv), 3) for k, lo, hi, dv in LOOK_FIELDS_RNG}
        return C
    # 运镜模式：旧配置没有 camera 字段时默认走新的 forwardTurn；非法值回退默认
    cam = raw.get('camera')
    C['camera'] = {'mode': norm_camera_mode(cam.get('mode') if isinstance(cam, dict) else 'forwardTurn')}
    # 场景：旧配置没有 scene 字段时默认 castle（原版魔幻城堡）；非法值回退 castle
    scn = raw.get('scene')
    Dscene = DEFAULT_CFG.get('scene') if isinstance(DEFAULT_CFG.get('scene'), dict) else {'mode': 'castle'}
    C['scene'] = {'mode': norm_scene_mode((scn.get('mode') if isinstance(scn, dict) else None) or Dscene.get('mode', 'castle'))}
    # 月亮位置：autoAvoid=true 时 x/y 是倾向位置，由网页按文字投影自动找空位；false 时严格使用 x/y
    Dmoon = DEFAULT_CFG.get('moon') if isinstance(DEFAULT_CFG.get('moon'), dict) else {'autoAvoid': True, 'x': -430, 'y': 468}
    moon = raw.get('moon')
    M = {'autoAvoid': bool(Dmoon.get('autoAvoid', True)), 'x': float(Dmoon.get('x', -430)), 'y': float(Dmoon.get('y', 468))}
    if isinstance(moon, dict):
        M['autoAvoid'] = as_bool(moon.get('autoAvoid'), M['autoAvoid'])
        M['x'] = rnd(clamp_num(moon.get('x'), -520, 520, M['x']), 1)
        M['y'] = rnd(clamp_num(moon.get('y'), 220, 680, M['y']), 1)
    C['moon'] = M
    # 画面/氛围全局参数（曝光/对比/饱和/泛光/烟雾/远雾）：缺省全 1.0（= 默认画面），逐项 clamp
    Dlook = DEFAULT_CFG.get('look') if isinstance(DEFAULT_CFG.get('look'), dict) else {}
    look = raw.get('look') if isinstance(raw.get('look'), dict) else {}
    LK = {}
    for k, lo, hi, dv in LOOK_FIELDS_RNG:
        base = Dlook.get(k, dv)
        try:
            base = float(base)
        except Exception:
            base = dv
        base = clamp_num(base, lo, hi, dv)
        LK[k] = rnd(clamp_num(look.get(k), lo, hi, base) if k in look else base, 3)
    C['look'] = LK
    t = raw.get('text')
    if isinstance(t, dict):
        C['text']['enabled'] = as_bool(t.get('enabled'), True)
        lines = t.get('lines')
        if isinstance(lines, list) and lines:
            raw_lines = lines[:3]
            # 旧配置没有 mode：按新默认“一轮齐放”归一化，并重排旧的多行起始秒（只迁移一次；保存后各字段齐全不再触发）
            legacy_mode = any((not isinstance(l, dict)) or (str(l.get('mode') or '').strip().lower() not in VALID_MODE_VALUES) for l in raw_lines)
            C['text']['lines'] = [norm_line(ln, i) for i, ln in enumerate(raw_lines)]
            if legacy_mode:
                reflow_text_starts(C['text']['lines'])
    fw = raw.get('fireworks')
    if isinstance(fw, dict):
        D = DEFAULT_CFG['fireworks']
        F = C['fireworks']
        F['seed'] = int(clamp_num(fw.get('seed'), 0, 2147483647, D['seed']))
        pl = fw.get('palettes', None)
        if isinstance(pl, list) and pl:
            arr = []
            for p in pl[:11]:
                try:
                    q = int(p)
                except Exception:
                    continue
                if 0 <= q <= 10:
                    arr.append(q)
            F['palettes'] = sorted(set(arr)) if arr and len(set(arr)) < 11 else None
        else:
            F['palettes'] = None
        cl = fw.get('clearance') if isinstance(fw.get('clearance'), dict) else {}
        F['clearance']['grow'] = rnd(clamp_num(cl.get('grow'), 0, 4, D['clearance']['grow']), 3)
        F['clearance']['core'] = rnd(clamp_num(cl.get('core'), 0.1, 1.2, D['clearance']['core']), 3)
        op = fw.get('opening') if isinstance(fw.get('opening'), dict) else {}
        F['opening']['count'] = int(round(clamp_num(op.get('count'), 0, 60, D['opening']['count'])))
        F['opening']['scaleLo'] = rnd(clamp_num(op.get('scaleLo'), 0.2, 3, D['opening']['scaleLo']), 3)
        F['opening']['scaleHi'] = rnd(clamp_num(op.get('scaleHi'), 0.2, 3, D['opening']['scaleHi']), 3)
        F['opening']['span'] = rnd(clamp_num(op.get('span'), 0, 2, D['opening']['span']), 3)
        rounds = fw.get('rounds')
        if isinstance(rounds, list):
            out = []
            for rd in rounds[:10]:
                if not isinstance(rd, dict):
                    continue
                out.append({
                    't': rnd(clamp_num(rd.get('t'), 0, 25, 5.0), 3),
                    'outer': int(round(clamp_num(rd.get('outer'), 0, 40, 10))),
                    'big': int(round(clamp_num(rd.get('big'), 0, 40, 4))),
                    'front': int(round(clamp_num(rd.get('front'), 0, 40, 2))),
                    'span': rnd(clamp_num(rd.get('span'), 0.05, 3, 0.42), 3),
                })
            F['rounds'] = out
        sc = fw.get('scales') if isinstance(fw.get('scales'), dict) else {}
        for k in ('outer', 'big', 'front', 'stream', 'centerBig', 'centerFront', 'centerMid', 'trigger'):
            F['scales'][k] = norm_pair(sc.get(k), 0.2, 3, D['scales'][k])
        F['scales']['willow'] = rnd(clamp_num(sc.get('willow'), 0.2, 3, D['scales']['willow']), 3)
        st = fw.get('stream') if isinstance(fw.get('stream'), dict) else {}
        F['stream']['enabled'] = as_bool(st.get('enabled'), True)
        F['stream']['times'] = norm_times(st.get('times'), D['stream']['times'], 80, 25)
        ce = fw.get('center') if isinstance(fw.get('center'), dict) else {}
        F['center']['enabled'] = as_bool(ce.get('enabled'), True)
        F['center']['times'] = norm_times(ce.get('times'), D['center']['times'], 80, 25)
        lim = ce.get('limit') if isinstance(ce.get('limit'), dict) else {}
        Dlim = D['center']['limit']
        F['center']['limit']['nxMax'] = rnd(clamp_num(lim.get('nxMax'), 0.2, 1.5, Dlim['nxMax']), 3)
        F['center']['limit']['nyMin'] = rnd(clamp_num(lim.get('nyMin'), -1.5, 1.5, Dlim['nyMin']), 3)
        F['center']['limit']['nyMax'] = rnd(clamp_num(lim.get('nyMax'), -1.5, 1.5, Dlim['nyMax']), 3)
        if F['center']['limit']['nyMax'] < F['center']['limit']['nyMin']:
            F['center']['limit']['nyMin'], F['center']['limit']['nyMax'] = F['center']['limit']['nyMax'], F['center']['limit']['nyMin']
        rgs = ce.get('ranges') if isinstance(ce.get('ranges'), dict) else {}
        Dr = D['center']['ranges']
        for k in ('k0', 'k1', 'k2'):
            src = rgs.get(k) if isinstance(rgs.get(k), dict) else {}
            F['center']['ranges'][k] = {
                'x': norm_pair(src.get('x'), -500, 500, Dr[k]['x']),
                'y': norm_pair(src.get('y'), 0, 420, Dr[k]['y']),
                'z': norm_pair(src.get('z'), -500, 400, Dr[k]['z']),
            }
        wl = fw.get('willow') if isinstance(fw.get('willow'), dict) else {}
        F['willow']['enabled'] = as_bool(wl.get('enabled'), True)
        F['willow']['t'] = rnd(clamp_num(wl.get('t'), 0, 25, D['willow']['t']), 3)
        F['willow']['count'] = int(round(clamp_num(wl.get('count'), 0, 8, D['willow']['count'])))
        tr = fw.get('trigger') if isinstance(fw.get('trigger'), dict) else {}
        F['trigger']['count'] = int(round(clamp_num(tr.get('count'), 0, 80, D['trigger']['count'])))
        F['trigger']['centerCount'] = int(round(clamp_num(tr.get('centerCount'), 0, 80, D['trigger']['centerCount'])))
        F['trigger']['scaleLo'] = rnd(clamp_num(tr.get('scaleLo'), 0.2, 3, D['trigger']['scaleLo']), 3)
        F['trigger']['scaleHi'] = rnd(clamp_num(tr.get('scaleHi'), 0.2, 3, D['trigger']['scaleHi']), 3)
    return C


# ------------------------------------------------------------------ persistence
def atomic_write(path, data):
    tmp = path + '.tmp.' + str(int(time.time() * 1000))
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    try:
        dfd = os.open(os.path.dirname(path), os.O_DIRECTORY)
        os.fsync(dfd)
        os.close(dfd)
    except Exception:
        pass


def save_live(cfg, note=''):
    os.makedirs(VERSIONS_DIR, exist_ok=True)
    atomic_write(WWW_CONFIG, cfg)
    ts = int(time.time() * 1000)
    vid = str(ts)
    with open(os.path.join(VERSIONS_DIR, vid + '.json'), 'w', encoding='utf-8') as f:
        json.dump({'id': vid, 'ts': ts, 'note': note or '', 'config': cfg}, f, ensure_ascii=False)
    try:
        os.chmod(os.path.join(VERSIONS_DIR, vid + '.json'), 0o600)
        files = sorted([x for x in os.listdir(VERSIONS_DIR) if x.endswith('.json')])
        for old in files[:-MAX_VERSIONS]:
            os.unlink(os.path.join(VERSIONS_DIR, old))
    except Exception:
        pass
    return ts


def list_versions():
    out = []
    try:
        for fn in os.listdir(VERSIONS_DIR):
            if not fn.endswith('.json'):
                continue
            p = os.path.join(VERSIONS_DIR, fn)
            try:
                with open(p, 'r', encoding='utf-8') as f:
                    d = json.load(f)
                out.append({'id': d.get('id', fn[:-5]), 'ts': d.get('ts', int(os.path.getmtime(p) * 1000)), 'note': d.get('note', '')})
            except Exception:
                continue
    except Exception:
        pass
    out.sort(key=lambda x: x['ts'], reverse=True)
    return out


def load_version(vid):
    if not re.match(r'^[0-9A-Za-z_-]+$', str(vid or '')):
        return None
    p = os.path.join(VERSIONS_DIR, str(vid) + '.json')
    if not os.path.isfile(p):
        return None
    with open(p, 'r', encoding='utf-8') as f:
        return json.load(f)


# ------------------------------------------------------------------ auth
def hash_password(pwd, salt, iters):
    return hashlib.pbkdf2_hmac('sha256', pwd.encode('utf-8'), salt, iters).hex()

def check_password(pwd):
    with open(AUTH_PATH, 'r', encoding='utf-8') as f:
        a = json.load(f)
    salt = base64.b64decode(a['salt'])
    h = hash_password(pwd, salt, int(a['iters']))
    return hmac.compare_digest(h, a['hash'])

def set_password(pwd):
    salt = os.urandom(16)
    iters = 120000
    a = {'salt': base64.b64encode(salt).decode('ascii'), 'iters': iters, 'hash': hash_password(pwd, salt, iters)}
    atomic_write(AUTH_PATH, a)
    try:
        os.chmod(AUTH_PATH, 0o600)
    except Exception:
        pass

def make_token():
    exp = int(time.time()) + SESSION_TTL
    msg = ('adm|%d' % exp).encode('ascii')
    sig = hmac.new(SECRET, msg, hashlib.sha256).hexdigest()
    return '%d.%s' % (exp, sig)

def verify_token(tok):
    try:
        exp_s, sig = tok.split('.', 1)
        exp = int(exp_s)
        if exp < int(time.time()):
            return False
        good = hmac.new(SECRET, ('adm|%d' % exp).encode('ascii'), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, good)
    except Exception:
        return False


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    server_version = 'FireworksAdmin/1.0'
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        sys.stdout.write('[%s] %s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), self.client_address[0], fmt % args))
        sys.stdout.flush()

    def _json(self, code, obj, extra_headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'SAMEORIGIN')
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _html(self, text):
        body = text.encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'SAMEORIGIN')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _cookie_token(self):
        raw = self.headers.get('Cookie', '')
        for part in raw.split(';'):
            kv = part.strip().split('=', 1)
            if len(kv) == 2 and kv[0] == COOKIE:
                return kv[1]
        return None

    def _authed(self):
        tok = self._cookie_token()
        return bool(tok and verify_token(tok))

    def _read_json(self):
        try:
            n = int(self.headers.get('Content-Length', '0'))
        except Exception:
            n = 0
        if n <= 0 or n > MAX_BODY:
            return None
        try:
            raw = self.rfile.read(n)
            return json.loads(raw.decode('utf-8'))
        except Exception:
            return None

    def do_GET(self):
        try:
            path = urllib_split(self.path)
            if path == '/' or path == '/index.html':
                try:
                    with open(ADMIN_HTML, 'r', encoding='utf-8') as f:
                        return self._html(f.read())
                except Exception:
                    return self._json(500, {'ok': False, 'error': 'admin.html missing'})
            if path == '/healthz':
                self.send_response(200)
                body = b'ok\n'
                self.send_header('Content-Type', 'text/plain')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == '/api/session':
                return self._json(200, {'ok': True, 'authed': self._authed()})
            if path == '/api/config':
                if not self._authed():
                    return self._json(401, {'ok': False, 'error': '未登录或登录已过期'})
                with LOCK:
                    with open(WWW_CONFIG, 'r', encoding='utf-8') as f:
                        cfg = normalize_config(json.load(f))
                    vs = list_versions()
                    mt = int(os.path.getmtime(WWW_CONFIG) * 1000)
                return self._json(200, {'ok': True, 'config': cfg, 'meta': {'updatedAt': mt, 'versions': len(vs), 'defaults': DEFAULT_CFG}})
            if path == '/api/versions':
                if not self._authed():
                    return self._json(401, {'ok': False, 'error': '未登录或登录已过期'})
                return self._json(200, {'ok': True, 'versions': list_versions()})
            if path == '/api/version':
                if not self._authed():
                    return self._json(401, {'ok': False, 'error': '未登录或登录已过期'})
                q = parse_query(self.path)
                d = load_version(q.get('id', ''))
                if not d:
                    return self._json(404, {'ok': False, 'error': '版本不存在'})
                return self._json(200, {'ok': True, 'version': {'id': d.get('id'), 'ts': d.get('ts'), 'note': d.get('note', ''), 'config': d.get('config')}})
            return self._json(404, {'ok': False, 'error': 'not found'})
        except Exception:
            traceback.print_exc()
            return self._json(500, {'ok': False, 'error': '服务器内部错误'})

    def do_POST(self):
        try:
            path = urllib_split(self.path)
            ip = self.client_address[0]
            if path == '/api/login':
                now = time.time()
                st = LOGIN_FAILS.get(ip, [0, 0])
                if st[1] > now:
                    return self._json(429, {'ok': False, 'error': '尝试次数过多，请 %d 秒后再试' % int(st[1] - now + 1)})
                body = self._read_json() or {}
                pwd = body.get('password', '')
                if not isinstance(pwd, str) or not check_password(pwd):
                    st[0] += 1
                    if st[0] >= 5:
                        st = [0, now + 60]
                    LOGIN_FAILS[ip] = st
                    return self._json(401, {'ok': False, 'error': '密码不正确'})
                LOGIN_FAILS.pop(ip, None)
                tok = make_token()
                return self._json(200, {'ok': True}, [('Set-Cookie', '%s=%s; Max-Age=%d; Path=/; HttpOnly; SameSite=Strict' % (COOKIE, tok, SESSION_TTL))])
            if path == '/api/logout':
                return self._json(200, {'ok': True}, [('Set-Cookie', '%s=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict' % COOKIE)])
            if not self._authed():
                return self._json(401, {'ok': False, 'error': '未登录或登录已过期'})
            if path == '/api/config':
                body = self._read_json()
                if not isinstance(body, dict) or not isinstance(body.get('config'), dict):
                    return self._json(400, {'ok': False, 'error': '请求格式不正确'})
                with LOCK:
                    cfg = normalize_config(body['config'])
                    ts = save_live(cfg, as_str(body.get('note'), '', 80))
                return self._json(200, {'ok': True, 'config': cfg, 'meta': {'updatedAt': ts}})
            if path == '/api/restore':
                body = self._read_json() or {}
                d = load_version(body.get('id'))
                if not d:
                    return self._json(404, {'ok': False, 'error': '版本不存在'})
                with LOCK:
                    cfg = normalize_config(d.get('config'))
                    ts = save_live(cfg, '回滚自 ' + str(body.get('id')))
                return self._json(200, {'ok': True, 'config': cfg, 'meta': {'updatedAt': ts}})
            if path == '/api/reset':
                with LOCK:
                    cfg = normalize_config(DEFAULT_CFG)
                    ts = save_live(cfg, '恢复默认配置')
                return self._json(200, {'ok': True, 'config': cfg, 'meta': {'updatedAt': ts}})
            if path == '/api/password':
                body = self._read_json() or {}
                old = body.get('old', '')
                new = body.get('new', '')
                if not isinstance(old, str) or not check_password(old):
                    return self._json(400, {'ok': False, 'error': '原密码不正确'})
                if not isinstance(new, str) or len(new) < 8 or len(new) > 64:
                    return self._json(400, {'ok': False, 'error': '新密码长度需为 8~64 位'})
                set_password(new)
                return self._json(200, {'ok': True})
            return self._json(404, {'ok': False, 'error': 'not found'})
        except Exception:
            traceback.print_exc()
            return self._json(500, {'ok': False, 'error': '服务器内部错误'})


def urllib_split(p):
    try:
        return p.split('?', 1)[0]
    except Exception:
        return p

def parse_query(p):
    out = {}
    if '?' in p:
        for kv in p.split('?', 1)[1].split('&'):
            if '=' in kv:
                k, v = kv.split('=', 1)
                out[k] = v
    return out


def ensure_initial():
    os.makedirs(VERSIONS_DIR, exist_ok=True)
    if not os.path.isfile(WWW_CONFIG):
        save_live(normalize_config(DEFAULT_CFG), '初始化默认配置')
    try:
        os.chmod(WWW_CONFIG, 0o644)
    except Exception:
        pass


def main():
    ensure_initial()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    sys.stdout.write('fireworks-admin listening on %s:%d\n' % (HOST, PORT))
    sys.stdout.flush()
    srv.serve_forever()


if __name__ == '__main__':
    main()
