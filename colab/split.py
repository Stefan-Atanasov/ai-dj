"""Colab GPU job: Demucs stems, beat_this beats, LRCLIB lyrics and Whisper (only without LRCLIB) per song."""
# AI-DJ Colab job v2 - everything the GPU should do per song, in one pass:
#   1. Demucs htdemucs song parts (vocals/drums/bass/other) -> Opus 128k
#   2. beat_this beats + downbeats (real bar grid, not a constant-BPM guess)
#   3. LRCLIB synced-lyrics lookup (saved, the laptop reuses it)
#   4. Whisper large-v3-turbo with word timestamps on the vocals part, only if LRCLIB has no synced lyrics
# Output per song: MyDrive/AI-DJ-colab/stems/<id>/{vocals,drums,bass,other}.opus, beats.json, lrclib.json[, whisper.json]
# Run in a Colab cell:   %run /content/drive/MyDrive/AI-DJ-colab/split.py     (%env REVERSE=1 / SHUFFLE=1 for extra tabs)
import os, sys, time, json, re, random, subprocess, threading, queue, shutil, unicodedata, urllib.request, urllib.parse
from pathlib import Path

if not os.environ.get('AIDJ_NO_PIP'):
    subprocess.run([sys.executable, '-m', 'pip', '-q', 'install', 'demucs', 'faster-whisper', 'soxr', 'rotary-embedding-torch',
                    'https://github.com/CPJKU/beat_this/archive/main.zip'], check=False)
import numpy as np, torch, soxr
from demucs.pretrained import get_model
from demucs.apply import apply_model

ROOT = Path(os.environ.get('AIDJ_ROOT', '/content/drive/MyDrive/AI-DJ-colab'))
MUSIC, STEMS, DONE = ROOT / 'music', ROOT / 'stems', ROOT / 'done'
for d in (MUSIC, STEMS, DONE): d.mkdir(parents=True, exist_ok=True)
META = json.loads((ROOT / 'meta.json').read_text(encoding='utf-8')) if (ROOT / 'meta.json').exists() else {}
SR = 44100
DEV = 'cuda' if torch.cuda.is_available() else 'cpu'
WHISPER = os.environ.get('AIDJ_WHISPER', 'large-v3-turbo')
LIMIT = int(os.environ.get('AIDJ_LIMIT', '0'))            # test runs: stop after N songs

if DEV == 'cuda':
    free, total = torch.cuda.mem_get_info()
    print(f'GPU memory free: {free/1e9:.1f} of {total/1e9:.1f} GB', flush=True)
    if free < 10e9:
        raise SystemExit('GPU memory is still used by an earlier run -> Runtime > Restart session, then run this cell again')
model = get_model('htdemucs').to(DEV).eval()
from beat_this.inference import Audio2Beats
beats_model = Audio2Beats(checkpoint_path='final0', device=DEV, dbn=False)


# ---------------------------------------------------------------- Whisper (faster-whisper, else transformers)
def _load_asr():
    """faster-whisper (needs CUDA 12) -> openai-whisper (torch, word timings, low memory) -> transformers (lines only)."""
    try:
        if DEV == 'cuda' and not (torch.version.cuda or '').startswith('12'):
            raise RuntimeError('CTranslate2 needs CUDA 12, this VM has ' + str(torch.version.cuda))
        from faster_whisper import WhisperModel
        wm = WhisperModel(WHISPER, device=DEV, compute_type='float16' if DEV == 'cuda' else 'int8')
        list(wm.transcribe(np.random.randn(32000).astype(np.float32) * 0.01, language='bg')[0])
        def run(y16, lang):
            segs, info = wm.transcribe(y16, language=lang, word_timestamps=True, vad_filter=True, beam_size=5,
                                       condition_on_previous_text=False)
            out = [{'s': round(s.start, 2), 'e': round(s.end, 2), 'text': s.text.strip(),
                    'words': [[round(w.start, 2), round(w.end, 2), w.word.strip()] for w in (s.words or [])]} for s in segs]
            return out, info.language
        print('whisper: faster-whisper', WHISPER, DEV, flush=True)
        return run
    except Exception as e:
        print('faster-whisper unavailable (%s)' % str(e)[:100], flush=True)
    try:
        subprocess.run([sys.executable, '-m', 'pip', '-q', 'install', 'openai-whisper'], check=False)
        import whisper as ow
        om = ow.load_model({'large-v3-turbo': 'turbo'}.get(WHISPER, WHISPER), device=DEV)
        om.transcribe(np.random.randn(32000).astype(np.float32) * 0.01, language='bg', fp16=DEV == 'cuda')
        def run(y16, lang):
            r = om.transcribe(y16, language=lang, word_timestamps=True, condition_on_previous_text=False,
                              fp16=DEV == 'cuda', verbose=None, temperature=(0.0, 0.4),
                              hallucination_silence_threshold=2.0)
            out = [{'s': round(s['start'], 2), 'e': round(s['end'], 2), 'text': s['text'].strip(),
                    'words': [[round(w['start'], 2), round(w['end'], 2), w['word'].strip()] for w in s.get('words', [])]}
                   for s in r['segments']]
            return out, r.get('language') or lang
        print('whisper: openai-whisper', WHISPER, DEV, flush=True)
        return run
    except Exception as e:
        print('openai-whisper unavailable (%s), using transformers (lines only)' % str(e)[:100], flush=True)
    from transformers import pipeline
    from transformers.utils import logging as tlog
    tlog.set_verbosity_error()
    import warnings; warnings.filterwarnings('ignore')
    asr = pipeline('automatic-speech-recognition', model='openai/whisper-' + WHISPER, device=0 if DEV == 'cuda' else -1,
                   dtype=torch.float16 if DEV == 'cuda' else torch.float32)
    def run(y16, lang):
        kw = {'task': 'transcribe', **({'language': lang} if lang else {})}
        r = asr({'raw': y16, 'sampling_rate': 16000}, chunk_length_s=30, batch_size=1, return_timestamps=True,
                generate_kwargs=kw)
        return [{'s': c['timestamp'][0], 'e': c['timestamp'][1], 'text': c['text'].strip(), 'words': []}
                for c in r.get('chunks', [])], lang
    print('whisper: transformers (lines only)', DEV, flush=True)
    return run


asr = _load_asr() if not (ROOT / 'NO_WHISPER').exists() else None
if asr is None:
    _asr_loaded = None
    def asr(y16, lang):                  # loaded on first use if the switch file is removed later
        global _asr_loaded
        _asr_loaded = _asr_loaded or _load_asr()
        return _asr_loaded(y16, lang)


# ---------------------------------------------------------------- LRCLIB (same rules as the laptop's analyze_song.py)
_BG = dict(zip('абвгдезийклмнопрстуфхъь', 'abvgdeziyklmnoprstufhay'))
_BG.update({'ж': 'zh', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh', 'щ': 'sht', 'ю': 'yu', 'я': 'ya'})
_LAT = str.maketrans({'č': 'c', 'ć': 'c', 'š': 's', 'ž': 'z', 'đ': 'dj'})

def norm(s):
    s = unicodedata.normalize('NFKC', s or '').lower().translate(_LAT)
    s = ''.join(_BG.get(c, c) for c in s)
    s = re.sub(r'\(.*?\)|\[.*?\]|feat\..*|ft\..*', '', s)
    return re.sub(r'[\W_]+', '', s)

def lrclib(artist, title, dur):
    first = re.split(r',|&| feat\.| ft\.| x ', artist, flags=re.I)[0].strip()
    clean = re.sub(r'\(.*?\)|\[.*?\]|feat\..*|ft\..*', '', title).strip()
    tries = [('get', {'artist_name': first, 'track_name': clean, 'duration': str(round(dur))}),
             ('search', {'artist_name': first, 'track_name': clean}), ('search', {'q': f'{first} {clean}'})]
    for kind, q in tries:
        url = f'https://lrclib.net/api/{kind}?' + urllib.parse.urlencode(q)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'AI-DJ/1.0'}), timeout=15) as r:
                d = json.loads(r.read().decode('utf-8', errors='replace'))
        except Exception:
            d = None
        time.sleep(1.0)
        cands = [d] if isinstance(d, dict) else (d or [])
        cands = [c for c in cands if c and c.get('syncedLyrics')
                 and (norm(clean) in norm(c.get('trackName', '')) or norm(c.get('trackName', '')) in norm(clean))]
        if cands:
            return min(cands, key=lambda c: abs(float(c.get('duration') or dur) - dur))
    return None


# ---------------------------------------------------------------- pipeline: prefetch (Drive + LRCLIB) -> GPU -> saver
def decode(path, sr=SR, ch=2):
    raw = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(path), '-f', 'f32le', '-ac', str(ch), '-ar', str(sr), '-'],
                         capture_output=True, timeout=300).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, ch).copy()

def todo():
    order = (ROOT / 'todo.txt').read_text().split() if (ROOT / 'todo.txt').exists() else []
    files = {p.stem: p for p in MUSIC.iterdir() if p.is_file() and not p.name.startswith('.')}
    done = {p.name for p in DONE.iterdir()}
    ids = [i for i in order if i in files and i not in done] + sorted(i for i in files if i not in order and i not in done)
    if os.environ.get('REVERSE'):
        ids = ids[::-1]
    if os.environ.get('SHUFFLE'):
        random.shuffle(ids)
    return [(i, files[i]) for i in ids]

gpu_q, save_q = queue.Queue(maxsize=3), queue.Queue(maxsize=3)
taken, tries = set(), {}

def prefetch():
    idle, sent = 0, 0
    while True:
        jobs = [(i, p) for i, p in todo() if i not in taken]
        if not jobs or (LIMIT and sent >= LIMIT):
            idle += 1
            if idle == 1 and not LIMIT: print('waiting for more uploads...', flush=True)
            if LIMIT or (idle > 20 and (ROOT / 'ALL_UPLOADED').exists()):
                gpu_q.put(None); return
            time.sleep(30); continue
        idle = 0
        for i, path in jobs[:4]:
            taken.add(i)
            if (DONE / i).exists() or not path.exists():
                continue
            try:
                y = decode(path)
                if len(y) < SR * 10: raise RuntimeError('too short / unreadable')
                if i not in META and (ROOT / 'meta.json').exists():   # guest request uploaded after start
                    try: META.update(json.loads((ROOT / 'meta.json').read_text(encoding='utf-8')))
                    except Exception: pass
                m = META.get(i, {})
                lr = lrclib(m.get('a', ''), m.get('t', ''), len(y) / SR) if m else None
                gpu_q.put((i, path, y, lr, m)); sent += 1
                if LIMIT and sent >= LIMIT: break
            except Exception as e:
                print('skip', i, str(e)[:120], flush=True)

def save(i, path, stems, extra):
    tmp = Path('/content/out' if Path('/content').exists() else ROOT / '_tmp') / i
    tmp.mkdir(parents=True, exist_ok=True)
    for name, y in stems.items():
        p = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'f32le', '-ar', str(SR), '-ac', '2', '-i', '-',
                            '-c:a', 'libopus', '-b:a', '128k', str(tmp / f'{name}.opus')], input=y.tobytes(), capture_output=True)
        if p.returncode: raise RuntimeError(p.stderr[-200:])
    for name, d in extra.items():
        (tmp / f'{name}.json').write_text(json.dumps(d, ensure_ascii=False), encoding='utf-8')
    dst = STEMS / i
    if dst.exists(): shutil.rmtree(dst)
    shutil.rmtree(STEMS / f'.{i}.part', ignore_errors=True)
    shutil.copytree(tmp, STEMS / f'.{i}.part')
    os.rename(STEMS / f'.{i}.part', dst)
    shutil.rmtree(tmp)
    (DONE / i).write_text('ok')
    if not LIMIT:
        try: os.remove(path)
        except OSError: pass

def saver():
    while True:
        job = save_q.get()
        try: save(*job)
        except Exception as e: print('save error', job[0], e, flush=True)
        save_q.task_done()

threading.Thread(target=prefetch, daemon=True).start()
threading.Thread(target=saver, daemon=True).start()
print('ready on', DEV, flush=True)

n, t0 = 0, time.time()
while True:
    item = gpu_q.get()
    if item is None: break
    i, path, y, lr, m = item
    if (DONE / i).exists():
        continue
    try:
        ts = time.time()
        wav = torch.from_numpy(np.ascontiguousarray(y.T))
        with torch.no_grad():
            out = apply_model(model, wav[None], device=DEV, split=True, overlap=0.1, progress=False)[0].cpu()
        stems = {name: out[k].numpy().T.astype(np.float32) for k, name in enumerate(model.sources)}
        del out, wav
        if DEV == 'cuda': torch.cuda.empty_cache()
        t_sep = time.time() - ts
        b, db = beats_model(y.mean(axis=1), SR)
        extra = {'beats': {'beats': [round(float(x), 3) for x in b], 'downbeats': [round(float(x), 3) for x in db]},
                 'lrclib': {k: lr.get(k) for k in ('artistName', 'trackName', 'duration', 'syncedLyrics')} if lr else {'none': True}}
        how = 'lyrics: lrclib' if lr else 'lyrics: none (whisper off)'
        tw = time.time()
        if not lr and not (ROOT / 'NO_WHISPER').exists():     # switch file on Drive: no restart needed
            v16 = soxr.resample(stems['vocals'].mean(axis=1), SR, 16000).astype(np.float32)
            segs, lang = asr(v16, None if m.get('foreign') else 'bg')
            extra['whisper'] = {'model': WHISPER, 'lang': lang, 'segments': segs}
            how = f'lyrics: whisper {len(segs)} lines ({time.time()-tw:.0f}s)'
        save_q.put((i, path, stems, extra))
        n += 1
        print(f'{n:4d}  song {i:>5s}  {time.time()-ts:4.1f}s (split {t_sep:.0f}s)  avg {(time.time()-t0)/n:4.1f}s/song   '
              f'{len(db)} downbeats  {how}', flush=True)
    except Exception as e:
        if DEV == 'cuda': torch.cuda.empty_cache()
        tries[i] = tries.get(i, 0) + 1
        if tries[i] < 3:
            taken.discard(i)                 # retry later
        print(('retry later ' if tries[i] < 3 else 'gave up ') + i, str(e)[:120], flush=True)
save_q.join()
print('ALL DONE', n)
