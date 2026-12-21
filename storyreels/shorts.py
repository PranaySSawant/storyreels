"""Shot-based short format ("The Last Whisperrs" style).

A short = list of beats. Each beat: one short spoken line (2-7 words) + one picture (AI cartoon illustration,
or a black screen), with camera motion, an effect and a caption with red key words. ~25-35 beats, 45-70 s.

Images: Pollinations (free; set POLLINATIONS_KEY for the faster, watermark-free tier).
Safety: every image is checked by NudeNet; flagged images are regenerated, then replaced by a black screen.
"""
import os, re, json, math, time, random, hashlib, subprocess, urllib.parse, multiprocessing as mp
import numpy as np, requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from . import tts, audio
from .art import K, OW, OH, W, H

FPS = 30
FONT = os.environ.get('FONT_SANS', '/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf')
LATIN = os.environ.get('FONT_LATIN', '/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf')
HANDLE = os.environ.get('IG_HANDLE', '@kahaniyapuranii')
RED = (235, 40, 40); WHITE = (250, 248, 242)

CARTOON = {
    'ghost': 'Indian horror cartoon animation still, 2D illustration with clean bold outlines, flat colours with soft cel shading, '
             'expressive cartoon characters, dark moody night lighting, deep blues and warm lamp glow, cinematic framing',
    'myth': 'Indian mythology cartoon animation still, 2D illustration with clean bold outlines, flat colours with soft cel shading, '
            'expressive cartoon characters, warm dramatic lighting, cinematic framing',
    'history': 'Indian historical cartoon animation still, 2D illustration with clean bold outlines, flat colours with soft cel shading, '
               'expressive cartoon characters, period costumes, dramatic lighting, cinematic framing',
}
# audio-drama-app look: photoreal epic film stills, teal shadows + gold highlights
CINEMATIC = {
    'fantasy': 'Cinematic photorealistic film still from an epic Indian fantasy series, hyper-detailed digital art, ancient Indian kingdom, '
               'ornate gold and dark iron armour, rich fabrics, dramatic rim lighting, volumetric haze and god rays, deep teal shadows and '
               'warm golden highlights, shallow depth of field, anamorphic lens, high-contrast blockbuster colour grade',
    'myth': 'Cinematic photorealistic film still from an epic Indian mythological series, hyper-detailed digital art, grand ancient temples and palaces, '
            'ornate gold jewellery and armour, dramatic rim lighting, volumetric haze and god rays, deep teal shadows and warm golden highlights, '
            'shallow depth of field, anamorphic lens, high-contrast blockbuster colour grade',
    'history': 'Cinematic photorealistic film still from an epic Indian historical drama, hyper-detailed, period-accurate costumes, armour and forts, '
               'dramatic rim lighting, dust and smoke haze, deep teal shadows and warm golden highlights, shallow depth of field, anamorphic lens, '
               'high-contrast blockbuster colour grade',
    'ghost': 'Cinematic photorealistic still from an Indian horror film, hyper-detailed, cold blue moonlight and warm oil-lamp glow, thick fog, '
             'deep shadows, eerie atmosphere, shallow depth of field, anamorphic lens, desaturated teal colour grade',
}
STYLE = CINEMATIC if os.environ.get('ART_STYLE', 'cinematic') == 'cinematic' else CARTOON


def style_for(genre):
    return STYLE.get(genre) or STYLE.get('myth') or STYLE['ghost']


SAFE = 'family-friendly, everyone fully clothed (armour, robes, kurta, saree), no nudity, no gore, no blood'
TAIL = 'vertical 9:16 frame, single scene, no text, no letters, no watermark, no border'

# ---------------------------------------------------------------- images + safety
_last = [0.0]
_detector = None
UNSAFE = {'FEMALE_BREAST_EXPOSED', 'FEMALE_GENITALIA_EXPOSED', 'MALE_GENITALIA_EXPOSED', 'BUTTOCKS_EXPOSED', 'ANUS_EXPOSED'}


def is_safe(path):
    global _detector
    try:
        if _detector is None:
            from nudenet import NudeDetector
            _detector = NudeDetector()
        hits = [d for d in _detector.detect(path) if d['class'] in UNSAFE and d['score'] > 0.35]
        if hits:
            print('image rejected by safety check:', [(h['class'], round(h['score'], 2)) for h in hits])
        return not hits
    except Exception as e:                      # if the detector can't run, don't use AI images at all
        print('safety check unavailable:', e)
        return False


def _fetch(prompt, seed, w=1080, h=1920):
    key = os.environ.get('POLLINATIONS_KEY')
    gap = 6 if key else 47          # anonymous tier: 1 image / 45 s per IP
    wait = gap - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()
    q = urllib.parse.quote(prompt[:1500], safe='')
    params = {'width': w, 'height': h, 'seed': seed, 'model': os.environ.get('IMAGE_MODEL', 'flux'), 'nologo': 'true', 'safe': 'true', 'enhance': 'false'}
    if key:
        r = requests.get(f'https://gen.pollinations.ai/image/{q}', params=params, headers={'Authorization': f'Bearer {key}'}, timeout=180)
    else:
        r = requests.get(f'https://image.pollinations.ai/prompt/{q}', params=params, timeout=180)
    if r.status_code == 200 and r.headers.get('content-type', '').startswith('image') and len(r.content) > 15000:
        return r.content
    raise RuntimeError(f'HTTP {r.status_code} {r.text[:150] if not r.headers.get("content-type", "").startswith("image") else ""}')


# ---- Google Gemini image models (paid API key with billing; built-in safety filters; reference images keep characters consistent)
GEMINI = 'https://generativelanguage.googleapis.com/v1beta'
_gmodel = None
_gdead = None          # set to the reason when the key can't make images (no billing / bad key) -> stop retrying


class GeminiFatal(RuntimeError):
    pass


def gemini_image_model():
    global _gmodel
    if _gmodel:
        return _gmodel
    if os.environ.get('GEMINI_IMAGE_MODEL'):
        _gmodel = os.environ['GEMINI_IMAGE_MODEL']; return _gmodel
    pref = ['gemini-3.1-flash-image', 'gemini-3.1-flash-image-preview', 'gemini-2.5-flash-image', 'gemini-3.1-flash-lite-image']
    try:
        r = requests.get(f'{GEMINI}/models', params={'key': os.environ['GEMINI_API_KEY'], 'pageSize': 200}, timeout=30)
        ids = [m['name'].split('/')[-1] for m in r.json().get('models', [])]
        _gmodel = next((p for p in pref if p in ids), next((i for i in ids if 'image' in i and 'flash' in i), pref[2]))
    except Exception:
        _gmodel = pref[2]
    print('gemini image model:', _gmodel)
    return _gmodel


def _gemini_image(prompt, refs=(), aspect='9:16'):
    import base64
    parts = []
    for name, path in refs:                                    # character reference sheets
        parts.append({'text': f'Reference image for {name} — keep exactly this face, hair, clothes and art style:'})
        parts.append({'inline_data': {'mime_type': 'image/jpeg', 'data': base64.b64encode(open(path, 'rb').read()).decode()}})
    parts.append({'text': prompt})
    body = {'contents': [{'role': 'user', 'parts': parts}],
            'generationConfig': {'responseModalities': ['IMAGE'], 'imageConfig': {'aspectRatio': aspect}}}
    for k in range(5):
        r = requests.post(f'{GEMINI}/models/{gemini_image_model()}:generateContent', params={'key': os.environ['GEMINI_API_KEY']},
                          json=body, timeout=180)
        t = r.text[:600]
        if r.status_code == 429 and ('limit: 0' in t or 'free_tier' in t.lower()):
            raise GeminiFatal('Gemini key has no image quota — enable billing on its Google Cloud project')
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(10 * (k + 1)); continue
        if r.status_code in (400, 401, 403, 404) and any(w in t for w in ('API key', 'API_KEY', 'billing', 'PERMISSION_DENIED', 'not found', 'NOT_FOUND')):
            raise GeminiFatal(f'Gemini image {r.status_code}: {t[:300]}')
        if r.status_code >= 400:
            raise RuntimeError(f'Gemini image {r.status_code}: {t[:300]}')
        for c in r.json().get('candidates', []):
            for p in (c.get('content') or {}).get('parts', []):
                d = p.get('inline_data') or p.get('inlineData')
                if d and d.get('data'):
                    return base64.b64decode(d['data'])
        raise RuntimeError('Gemini returned no image (blocked by safety filter?)')
    raise RuntimeError('Gemini image: still rate-limited')


def backend():
    b = os.environ.get('IMAGE_BACKEND')
    if b:
        return b
    return 'gemini' if os.environ.get('GEMINI_API_KEY') else 'none'   # free Pollinations is off: unsafe + off-prompt


def make_image(prompt, path, seed, tries=4, refs=()):
    """Returns path, or None (caller shows a black screen)."""
    if os.path.exists(path):
        return path
    global _gdead
    be = backend()
    if be == 'none' or (be == 'gemini' and _gdead):
        return None
    for k in range(tries):
        try:
            if be == 'gemini':
                data = _gemini_image(prompt + ('' if k == 0 else ' Keep it family-friendly and fully clothed.'), refs)
            else:
                data = _fetch(prompt + ('' if k < 2 else ', modest, fully clothed, wholesome'), seed + k * 7919)
        except GeminiFatal as e:
            _gdead = str(e); print('IMAGE BACKEND DISABLED:', e); return None
        except Exception as e:
            print('image error:', str(e)[:160]); time.sleep(8 * (k + 1)); continue
        tmp = path + '.tmp.jpg'
        open(tmp, 'wb').write(data)
        try:
            Image.open(tmp).convert('RGB').save(tmp, quality=95)
        except Exception:
            continue
        if is_safe(tmp):
            os.replace(tmp, path)
            return path
        os.remove(tmp)
    return None


def seed_of(*xs):
    return int(hashlib.md5('|'.join(map(str, xs)).encode()).hexdigest()[:8], 16) % 900000 + 1000


SHORT_STYLE = {   # free models only read ~70 tokens: subject first, then a compact style
    'fantasy': 'cinematic photorealistic epic Indian fantasy film still, dramatic rim light, haze, teal and gold colour grade',
    'myth': 'cinematic photorealistic epic Indian mythological film still, dramatic rim light, haze, teal and gold colour grade',
    'history': 'cinematic photorealistic Indian historical epic film still, dramatic light, dust haze, teal and gold colour grade',
    'ghost': 'cinematic photorealistic Indian horror film still, cold moonlight, fog, deep shadows',
}


def _short_look(look, head=6, tail=9):
    """Who they are (start of the look) + what they wear (end of the look) — free models drop the rest."""
    w = look.replace(',', '').split()
    return ' '.join(w if len(w) <= head + tail else w[:head] + w[-tail:])


def shot_prompt(short, beat):
    """Subject first (what is in the frame), then who the characters are, then the style."""
    genre = short.get('genre', 'ghost')
    chars = short.get('characters', {})
    desc = beat['shot']
    compact = backend() != 'gemini'
    looks = []
    for cid, c in chars.items():                # {id} placeholders -> fixed character description
        tag = '{' + cid + '}'
        if tag in desc:
            name = c.get('name_en', cid)
            if compact and c.get('look'):
                desc = desc.replace(tag, f"{name} ({_short_look(c['look'])})", 1).replace(tag, name)
            else:
                desc = desc.replace(tag, name)
                looks.append(f"{name}: {c.get('look', '')}")
    if compact:
        style = SHORT_STYLE.get(genre, SHORT_STYLE['myth']) if STYLE is CINEMATIC else style_for(genre)
        return f"{desc}. {style}, fully clothed, no text"
    who = (' Characters — ' + '; '.join(looks) + '.') if looks else ''
    return f"Shot: {desc}.{who} Style: {style_for(genre)}. {SAFE}. {TAIL}"


def character_sheets(short, workdir, log=print):
    """One reference portrait per character (Gemini), reused in every shot so faces/clothes stay the same.
    Sheets can be passed in short['sheets'] to keep characters identical across parts."""
    sheets = dict(short.get('sheets') or {})
    if backend() != 'gemini':
        return {}
    style = style_for(short.get('genre', 'ghost'))
    for cid, c in (short.get('characters') or {}).items():
        if not c.get('look') or (cid in sheets and os.path.exists(sheets[cid])):
            continue
        p = os.path.join(workdir, f'sheet_{cid}.jpg')
        prompt = (f"{style}. {SAFE}. Character reference sheet: full upper-body portrait of {c.get('name_en', cid)} — {c['look']}. "
                  f"Plain dark background, neutral expression, facing the viewer, centred. No text.")
        if make_image(prompt, p, seed_of(cid), refs=()):
            sheets[cid] = p
            log(f'character sheet: {cid}')
    return sheets


def generate_images(short, workdir, log=print):
    """One image per distinct shot; beats with same=true reuse the previous image. Returns list of paths/None."""
    os.makedirs(workdir, exist_ok=True)
    paths, prev, made = [], None, 0
    base = seed_of(short.get('story_id'), short.get('part'))
    sheets = character_sheets(short, workdir, log)
    short['_sheets'] = sheets
    cap = int(os.environ.get('MAX_IMAGES', '22'))
    for i, b in enumerate(short['beats']):
        if b.get('same') and paths:
            paths.append(paths[-1]); continue
        if b.get('shot') in (None, '', 'black'):
            paths.append(None); continue
        if made >= cap:                                    # cost cap: reuse the last picture
            paths.append(prev); continue
        refs = [(short['characters'][cid].get('name_en', cid), sp) for cid, sp in sheets.items() if '{' + cid + '}' in (b.get('shot') or '')]
        p = make_image(shot_prompt(short, b), os.path.join(workdir, f'shot{i:02d}.jpg'), base + i, refs=refs)
        paths.append(p); prev = p or prev; made += 1
        log(f'image {i + 1}/{len(short["beats"])}: {"ok" if p else "BLACK (failed/unsafe)"}')
    if made and not any(paths):
        raise RuntimeError(f'No pictures could be made ({_gdead or "image backend " + backend()}) — not rendering an all-black reel')
    return paths


# ---------------------------------------------------------------- text
_fonts = {}


def font(path, size):
    k = (path, size)
    if k not in _fonts:
        _fonts[k] = ImageFont.truetype(path, size * K, layout_engine=ImageFont.Layout.RAQM)
    return _fonts[k]


def words(text):
    out, hot = [], False
    for w in text.split():
        g = False
        for ch in w:
            if ch == '*':
                hot = not hot; g = g or hot
            elif hot:
                g = True
        if w.replace('*', ''):
            out.append((w.replace('*', ''), g))
    return out


def caption_layer(text, y_frac=0.74, size=50, center=False):
    lay = Image.new('RGBA', (OW, OH), (0, 0, 0, 0)); d = ImageDraw.Draw(lay)
    f = font(FONT, size); sp = d.textlength(' ', font=f)
    ws = words(text)
    lines, cur, cw = [], [], 0
    for w, g in ws:
        ww = d.textlength(w, font=f)
        if cur and cw + sp + ww > 640 * K:
            lines.append((cur, cw)); cur, cw = [], 0
        cur.append((w, g, ww)); cw += (sp if len(cur) > 1 else 0) + ww
    if cur:
        lines.append((cur, cw))
    lh = size * 1.45 * K
    y = (OH * 0.5 - len(lines) * lh / 2) if center else OH * y_frac
    for ln, lw in lines:
        x = (OW - lw) / 2
        for w, g, ww in ln:
            d.text((x + 3 * K, y + 4 * K), w, font=f, fill=(0, 0, 0, 170))
            d.text((x, y), w, font=f, fill=(RED if g else WHITE) + (255,), stroke_width=4 * K, stroke_fill=(0, 0, 0, 255))
            x += ww + sp
        y += lh
    bb = lay.getbbox()
    return (lay.crop(bb), bb[:2]) if bb else None


def watermark_layer():
    lay = Image.new('RGBA', (OW, OH), (0, 0, 0, 0)); d = ImageDraw.Draw(lay)
    f = font(LATIN, 15); tw = d.textlength(HANDLE, font=f)
    x, y = OW - tw - 34 * K, 126 * K
    d.rounded_rectangle([x - 40 * K, y - 4 * K, x - 16 * K, y + 20 * K], 7 * K, outline=(255, 255, 255, 170), width=2 * K)
    d.ellipse([x - 33 * K, y + 3 * K, x - 23 * K, y + 13 * K], outline=(255, 255, 255, 170), width=2 * K)
    d.text((x, y), HANDLE, font=f, fill=(255, 255, 255, 170))
    bb = lay.getbbox()
    return lay.crop(bb), bb[:2]


# ---------------------------------------------------------------- the short
class Short:
    def __init__(self, short, workdir):
        self.s = short; self.wd = workdir
        os.makedirs(workdir, exist_ok=True)
        self.beats = short['beats']
        self.genre = short.get('genre', 'ghost')
        self.chars = short.get('characters', {})

    def voices(self):
        self.durs, self.starts = [], []
        t = 0.25
        for i, b in enumerate(self.beats):
            sp = b.get('speaker', 'narrator')
            style = self.s.get('narrator_voice', 'narrator') if sp == 'narrator' else self.chars.get(sp, {}).get('voice', 'man')
            d = tts.synth(b['text'].replace('*', ''), style, f'{self.wd}/v{i:02d}.wav')
            self.starts.append(t); self.durs.append(d)
            t += d + (0.35 if b.get('pause') or b.get('shot') == 'black' else 0.12)
        self.total = t + 0.9
        self.spans = [(0 if i == 0 else self.starts[i], self.starts[i + 1] if i + 1 < len(self.beats) else self.total) for i in range(len(self.beats))]
        import soundfile as sf
        self.env = []
        for i in range(len(self.beats)):
            a, sr = sf.read(f'{self.wd}/v{i:02d}.wav')
            hop = sr // FPS
            self.env.append(np.array([np.sqrt(np.mean(a[k * hop:(k + 1) * hop] ** 2) + 1e-9) for k in range(len(a) // hop + 1)]))

    def mix(self, out):
        scares = [self.starts[i] for i, b in enumerate(self.beats) if b.get('scare')]
        intense = [self.spans[i] for i, b in enumerate(self.beats) if b.get('scare') or b.get('fx') == 'shake']
        audio.build_mix(self.total, [(f'{self.wd}/v{i:02d}.wav', s) for i, s in enumerate(self.starts)], intense, [0.05], [],
                        [], out, seed=seed_of(self.s.get('story_id')), genre={'fantasy': 'history'}.get(self.genre, self.genre), stings=scares)

    def prepare(self, images):
        self.images = images
        self._img = {}
        self.wm = watermark_layer()
        self.cap = [caption_layer(b['text'], center=(images[i] is None)) for i, b in enumerate(self.beats)]
        y = np.linspace(0, 1, OH)[:, None]
        g = (np.clip((y - 0.6) / 0.4, 0, 1) ** 1.4 * 190).astype(np.uint8)
        self.grad = Image.new('RGBA', (OW, OH), (0, 0, 0, 255)); self.grad.putalpha(Image.fromarray(np.repeat(g, OW, 1)))
        yy, xx = np.mgrid[0:OH:4, 0:OW:4]
        r = np.sqrt(((xx - OW / 2) / (OW * 0.72)) ** 2 + ((yy - OH / 2) / (OH * 0.68)) ** 2)
        v = Image.fromarray((np.clip(r - 0.5, 0, 1) * 330).clip(0, 190).astype(np.uint8)).resize((OW, OH))
        self.vig = Image.new('RGBA', (OW, OH), (0, 0, 0, 255)); self.vig.putalpha(v)

    def img(self, i):
        p = self.images[i]
        if p not in self._img:
            if len(self._img) > 3:
                self._img.pop(next(iter(self._img)))
            im = Image.open(p).convert('RGB')
            sc = max(OW * 1.18 / im.width, OH * 1.18 / im.height)
            self._img[p] = im.resize((int(im.width * sc), int(im.height * sc)), Image.LANCZOS)
        return self._img[p]

    def beat_at(self, t):
        for i, (a, b) in enumerate(self.spans):
            if a <= t < b:
                return i
        return len(self.spans) - 1

    def frame(self, t):
        i = self.beat_at(t); b = self.beats[i]
        a0, a1 = self.spans[i]; u = min(1, (t - a0) / max(a1 - a0, 0.1))
        rnd = random.Random(int(t * 1000))
        # one continuous camera move across beats that share the same picture
        j = i
        while j > 0 and self.images[j - 1] == self.images[i] and self.images[i] is not None:
            j -= 1
        k = i
        while k + 1 < len(self.beats) and self.images[k + 1] == self.images[i] and self.images[i] is not None:
            k += 1
        U = min(1, (t - self.spans[j][0]) / max(self.spans[k][1] - self.spans[j][0], 0.1))
        if self.images[i] is None:
            im = Image.new('RGBA', (OW, OH), (0, 0, 0, 255))
        else:
            src = self.img(i)
            mot = self.beats[j].get('motion', 'zoom_in')
            z = {'zoom_in': 1.0 + 0.14 * U, 'zoom_out': 1.14 - 0.14 * U, 'push': 1.0 + 0.30 * U ** 1.5}.get(mot, 1.06)
            cw, ch = src.width / 1.18 / z, src.height / 1.18 / z
            cx, cy = src.width / 2, src.height / 2
            if mot == 'pan_left':
                cx += (0.5 - U) * (src.width - cw) * 0.9
            elif mot == 'pan_right':
                cx -= (0.5 - U) * (src.width - cw) * 0.9
            elif mot == 'pan_up':
                cy += (0.5 - U) * (src.height - ch) * 0.9
            elif mot == 'pan_down':
                cy -= (0.5 - U) * (src.height - ch) * 0.9
            if b.get('scare') and t - a0 < 0.5:
                z2 = 1.2 - 0.2 * ((t - a0) / 0.5); cw, ch = cw / z2 * 1.0, ch / z2 * 1.0
            if b.get('scare') and t - a0 < 0.5 or b.get('fx') == 'shake':
                cx += rnd.uniform(-1, 1) * 14 * K; cy += rnd.uniform(-1, 1) * 14 * K
            cx = min(max(cx, cw / 2), src.width - cw / 2); cy = min(max(cy, ch / 2), src.height - ch / 2)
            im = src.transform((OW, OH), Image.EXTENT, (cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2), Image.BILINEAR).convert('RGBA')
            fx = b.get('fx', 'none')
            if fx == 'drip':
                self.drips(im, t)
            elif fx == 'rain':
                self.rain(im, t)
            elif fx == 'fog':
                self.fog(im, t)
            if fx == 'flicker' or (self.genre == 'ghost' and random.Random(int(t * 10)).random() < 0.04):
                if random.Random(int(t * 14)).random() < 0.5:
                    im.alpha_composite(Image.new('RGBA', (OW, OH), (0, 0, 0, 140)))
            if b.get('scare') and t - a0 < 0.07:
                im.alpha_composite(Image.new('RGBA', (OW, OH), (235, 255, 245, 190)))
            im.alpha_composite(self.vig)
            im.alpha_composite(self.grad)
        if t >= self.starts[i] - 0.05 and self.cap[i]:
            c, off = self.cap[i]
            if t - self.starts[i] < 0.12:                         # quick pop-in
                s = 0.9 + 0.1 * (t - self.starts[i]) / 0.12
                c = c.resize((max(1, int(c.width * s)), max(1, int(c.height * s))), Image.BILINEAR)
                off = (int(off[0] + (self.cap[i][0].width - c.width) / 2), int(off[1] + (self.cap[i][0].height - c.height) / 2))
            im.alpha_composite(c, off)
        im.alpha_composite(self.wm[0], self.wm[1])
        if self.s.get('loop', True) and t > self.total - 0.6:     # seamless loop into the first frame
            if not hasattr(self, '_first'):
                self._first = self.frame_noloop(0.3)
            im = Image.blend(im, self._first, min(1, (t - (self.total - 0.6)) / 0.6))
        return im.convert('RGB')

    def frame_noloop(self, t):
        keep = self.s.get('loop', True); self.s['loop'] = False
        try:
            return self.frame(t).convert('RGBA')
        finally:
            self.s['loop'] = keep

    # ---- effects
    def drips(self, im, t):
        d = ImageDraw.Draw(im); r = random.Random(3)
        for _ in range(10):
            x = r.uniform(0.1, 0.9) * OW; sp = r.uniform(0.25, 0.6); ph = r.uniform(0, 1)
            y = ((t * sp + ph) % 1.0) * OH
            d.ellipse([x - 7 * K, y - 12 * K, x + 7 * K, y + 10 * K], fill=(190, 230, 255, 170))

    def rain(self, im, t):
        lay = Image.new('RGBA', (OW, OH), (0, 0, 0, 0)); d = ImageDraw.Draw(lay); r = random.Random(int(t * 24))
        for _ in range(140):
            x = r.uniform(0, OW); y = r.uniform(0, OH)
            d.line([(x, y), (x - 8 * K, y + 40 * K)], fill=(200, 210, 230, 90), width=2 * K)
        im.alpha_composite(lay)

    def fog(self, im, t):
        if not hasattr(self, '_fogl'):
            lay = Image.new('RGBA', (int(OW * 1.6), OH), (0, 0, 0, 0)); d = ImageDraw.Draw(lay); r = random.Random(7)
            for _ in range(20):
                x = r.uniform(-0.2, 1.5) * OW; y = r.uniform(0.55, 1.0) * OH
                d.ellipse([x, y, x + r.uniform(0.35, 0.7) * OW, y + r.uniform(0.05, 0.1) * OH], fill=(190, 210, 220, 60))
            self._fogl = lay.filter(ImageFilter.GaussianBlur(30 * K))
        off = int((t * 30 * K) % (OW * 0.6))
        im.alpha_composite(self._fogl.crop((off, 0, off + OW, OH)))


_SH = None


def _work(job):
    a, b, out = job
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{OW}x{OH}', '-r', str(FPS), '-i', '-',
                          '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '19', '-pix_fmt', 'yuv420p', out + '.tmp.mp4'], stdin=subprocess.PIPE)
    for f in range(a, b):
        p.stdin.write(_SH.frame(f / FPS).tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError('ffmpeg failed')
    os.replace(out + '.tmp.mp4', out)
    return out


def render_short(short, workdir, out_mp4, log=print):
    global _SH
    sh = Short(short, workdir)
    log('voices...'); sh.voices()
    log(f'{len(sh.beats)} beats, {sh.total:.1f}s; images...')
    images = generate_images(short, os.path.join(workdir, 'img'), log=log)
    log('music + mix...'); sh.mix(f'{workdir}/mix.wav')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', f'{workdir}/mix.wav', '-af', 'loudnorm=I=-14:TP=-1', '-ar', '48000', f'{workdir}/mix_n.wav'], check=True)
    sh.prepare(images)
    _SH = sh
    nf = int(sh.total * FPS)
    nw = max(1, min(os.cpu_count() or 1, int(os.environ.get('RENDER_WORKERS', '3'))))
    cuts = [round(nf * k / nw) for k in range(nw + 1)]
    jobs = [(cuts[k], cuts[k + 1], f'{workdir}/p{k}.mp4') for k in range(nw)]
    log(f'rendering {nf} frames...')
    if nw == 1:
        parts = [_work(jobs[0])]
    else:
        with mp.get_context('fork').Pool(nw) as pool:
            parts = pool.map(_work, jobs)
    with open(f'{workdir}/list.txt', 'w') as f:
        for p in parts:
            f.write(f"file '{os.path.abspath(p)}'\n")
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', f'{workdir}/list.txt', '-c', 'copy', f'{workdir}/v.mp4'], check=True)
    base = out_mp4.rsplit('.', 1)[0]
    master = f'{base}_4k.mp4' if K >= 3 else out_mp4
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', f'{workdir}/v.mp4', '-i', f'{workdir}/mix_n.wav', '-map', '0:v', '-map', '1:a', '-c:v', 'copy',
                    '-c:a', 'aac', '-b:a', '192k', '-shortest', '-movflags', '+faststart', master + '.tmp.mp4'], check=True)
    os.replace(master + '.tmp.mp4', master)
    if master != out_mp4:
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', master, '-vf', 'scale=1080:1920:flags=lanczos', '-c:v', 'libx264', '-preset', 'slow',
                        '-crf', '17', '-maxrate', '20M', '-bufsize', '40M', '-pix_fmt', 'yuv420p', '-c:a', 'copy', '-movflags', '+faststart',
                        out_mp4 + '.tmp.mp4'], check=True)
        os.replace(out_mp4 + '.tmp.mp4', out_mp4)
    cover = base + '_cover.jpg'
    sh.frame_noloop(min(1.5, sh.total / 3)).convert('RGB').resize((1080, 1920)).save(cover, quality=92)
    n_img = sum(1 for p in images if p)
    log(f'done: {sh.total:.1f}s, {n_img} beats with pictures, {len(images) - n_img} black screens')
    return out_mp4, cover, sh.total
