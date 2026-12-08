"""Hindi TTS.

Primary: Microsoft neural voices via edge-tts (hi-IN Madhur / Swara) — natural, human-like.
Fallback: offline Piper voices (used automatically if edge-tts fails or TTS_ENGINE=piper).
Each character style = voice + pitch/rate shaping + light room tone so it sounds recorded, not synthetic.
"""
import os, subprocess, wave, asyncio, re
from functools import lru_cache

VOICES_DIR = os.environ.get('PIPER_VOICES_DIR', os.path.join(os.path.dirname(__file__), '..', 'voices'))
ENGINE = os.environ.get('TTS_ENGINE', 'edge')

# style: (edge voice, edge rate, edge pitch, piper model, piper semitones, piper speed, extra ffmpeg filter)
VOICE_STYLES = {
    # small, natural adjustments only — big pitch shifts on neural voices are what makes them sound robotic
    'narrator':    ('hi-IN-MadhurNeural', '-4%', '+0Hz', 'rohan', 0.0, 0.92, ''),
    'man':         ('hi-IN-MadhurNeural', '+2%', '-4Hz', 'pratham', -1.0, 0.97, ''),
    'young_man':   ('hi-IN-MadhurNeural', '+5%', '+6Hz', 'pratham', 2.0, 1.05, ''),
    'old_man':     ('hi-IN-MadhurNeural', '-10%', '-10Hz', 'rohan', -3.0, 0.90, ''),
    'villain':     ('hi-IN-MadhurNeural', '-8%', '-12Hz', 'rohan', -5.0, 0.92, ''),
    'divine':      ('hi-IN-MadhurNeural', '-10%', '-6Hz', 'rohan', -2.0, 0.88, ',aecho=0.9:0.4:60:0.12'),
    'woman':       ('hi-IN-SwaraNeural', '+0%', '+0Hz', 'priyamvada', 0.0, 0.97, ''),
    'young_woman': ('hi-IN-SwaraNeural', '+4%', '+6Hz', 'priyamvada', 1.5, 1.02, ''),
    'old_woman':   ('hi-IN-SwaraNeural', '-8%', '-8Hz', 'priyamvada', -2.0, 0.92, ''),
    'child':       ('hi-IN-SwaraNeural', '+6%', '+18Hz', 'pratham', 4.0, 1.08, ''),
    'ghost_female': ('hi-IN-SwaraNeural', '-14%', '-10Hz', 'priyamvada', -2.0, 0.88, ',aecho=0.8:0.7:120|240:0.35|0.2'),
    'whisper':     ('hi-IN-SwaraNeural', '-8%', '-4Hz', 'priyamvada', 0.0, 0.92, ''),
}
# clean, broadcast-style finish (no artificial room/echo): gentle warmth + light compression
FINISH = 'highpass=f=60,equalizer=f=160:t=q:w=1:g=1.5,acompressor=threshold=-20dB:ratio=2:attack=15:release=200,loudnorm=I=-16:TP=-1.5'


def _speakable(text):
    return any(ch.isalpha() for ch in text)


def _prep(text):
    t = text.replace('…', '...').replace('*', '')
    t = re.sub(r'[“”"‘’]', '', t)
    t = re.sub(r'\s*\.\.\.\s*', '... ', t)
    return re.sub(r'\s+', ' ', t).strip()


def _edge(text, voice, rate, pitch, out_mp3):
    import edge_tts, time

    async def go(r, p):
        await edge_tts.Communicate(_prep(text), voice, rate=r, pitch=p).save(out_mp3)
    last = None
    for k, (r, p) in enumerate([(rate, pitch), (rate, pitch), ('+0%', '+0Hz'), ('+0%', '+0Hz')]):
        try:
            asyncio.run(go(r, p))
            if os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 1000:
                return
            last = 'empty audio'
        except Exception as e:
            last = e
        time.sleep(2 + 3 * k)
    raise RuntimeError(f'edge-tts: {last}')


@lru_cache(None)
def _voice(model):
    from piper import PiperVoice
    return PiperVoice.load(os.path.join(VOICES_DIR, f'hi_IN-{model}-medium.onnx'))


def _piper(text, model, semi, speed, raw_wav):
    from piper import SynthesisConfig
    v = _voice(model)
    with wave.open(raw_wav, 'wb') as w:
        v.synthesize_wav(text, w, syn_config=SynthesisConfig(length_scale=1 / speed, noise_scale=0.75, noise_w_scale=0.9))
    sr = v.config.sample_rate
    f = 2 ** (semi / 12)
    return f'asetrate={int(sr * f)},aresample=44100,atempo={1 / f:.4f},'


_edge_ok = None


def synth(text, style, out_wav):
    """write 44.1k mono wav, return duration seconds"""
    global _edge_ok
    ev, rate, pitch, model, semi, speed, extra = VOICE_STYLES.get(style, VOICE_STYLES['man'])
    if not _speakable(text):
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=mono', '-t', '0.6', out_wav], check=True)
        return 0.6
    src, pre = None, ''
    if ENGINE == 'edge' and _edge_ok is not False:
        try:
            src = out_wav + '.mp3'
            _edge(text, ev, rate, pitch, src)
            if _edge_ok is None:
                print('tts: using Microsoft neural voices (edge-tts)')
            _edge_ok = True
        except Exception as e:
            print('tts: edge-tts failed, using piper:', str(e)[:200])
            if _edge_ok is None:
                _edge_ok = False          # first call failed -> don't keep retrying for this reel
            src = None
    if src is None:
        src = out_wav + '.raw.wav'
        pre = _piper(text, model, semi, speed, src)
    af = f"{pre}aresample=44100,silenceremove=start_periods=1:start_threshold=-50dB{extra},{FINISH}"
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', src, '-af', af, '-ar', '44100', '-ac', '1', out_wav], check=True)
    os.remove(src)
    with wave.open(out_wav) as w:
        return w.getnframes() / w.getframerate()
