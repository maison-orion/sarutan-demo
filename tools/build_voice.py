#!/usr/bin/env python3
"""単語と例文の声（録音の代わりの AI 音声）を ElevenLabs で作って assets/ に置く。

  python3 tools/build_voice.py --label f --voice <voice_id>     # Chika さんの声
  python3 tools/build_voice.py --label m --voice <voice_id>     # 男性（おさるさん）の声
  python3 tools/build_voice.py --label f --voice <voice_id> --dry       # 文字数だけ数える
  python3 tools/build_voice.py --label f --voice <voice_id> --only explore:ex --take 1   # 1つだけ録り直す
  python3 tools/build_voice.py --label m --voice <voice_id> --via <お手本の voice_id>     # 英語の読み方はお手本の声、声の色は --voice の人

--via をつけると、まずお手本の声（英語が母語の声）で読ませ、その音声を --voice の声に変える（声の変換）。
発音と抑揚はお手本のまま、声の色だけが変わる。日本語なまりのある録音から作った声を、英語の読み上げに使うときに使う。

出力: assets/voice-<label>-<単語>-w.mp3（単語）と assets/voice-<label>-<単語>-ex.mp3（例文）。
読む文は index.template.html の WORDS から取る。作った音は tools/.voice-cache に残すので、
同じ声・同じ文・同じ take なら文字数を使わない。
鍵は ~/.config/elevenlabs/api_key から読む（画面には出さない）。
"""
import argparse
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "index.template.html"
ASSETS = ROOT / "assets"
CACHE = ROOT / "tools" / ".voice-cache"
KEY_FILE = pathlib.Path.home() / ".config" / "elevenlabs" / "api_key"
API = "https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=mp3_44100_128"
STS_API = "https://api.elevenlabs.io/v1/speech-to-speech/{voice}?output_format=mp3_44100_128"
MODEL = "eleven_v3"
VIA_MODEL = "eleven_multilingual_v2"   # お手本の読みは、読み方が安定しているこのモデルで作る
STS_MODEL = "eleven_english_sts_v2"
TEMPO = {"w": 1.0, "ex": 0.93}   # 例文は少しだけゆっくり（学ぶ人向け）
# 採用した録り直しの番号（--take を付けないときに使う）。短い単語は、声の変換で聞き取りにくくなることがあるので、
# 文字に起こして確かめ、聞き取れた回を選んだ（2026-11-13・m は --via つきで作ったとき）
TAKES = {"m": {"qualified:w": 1, "silly:w": 1, "genuine:w": 1}}


def words():
    html = TEMPLATE.read_text(encoding="utf-8")
    ids = re.findall(r"id: '([a-z]+)', word: '([a-z]+)', ipa:", html)
    exs = re.findall(r"""ex: \{ en: (["'])(.+?)\1, ja:""", html)
    if len(ids) != len(exs) or not ids:
        sys.exit(f"単語と例文の数が合わない: {len(ids)} / {len(exs)}")
    return [(i, w, re.sub(r"[\[\]]", "", e[1])) for (i, w), e in zip(ids, exs)]


def convert(voice, src, take):
    """src の音声を voice の声に変える（読み方はそのまま）。"""
    data = src.read_bytes()
    h = hashlib.sha1(f"sts|{voice}|{STS_MODEL}|{take}|".encode() + data).hexdigest()[:16]
    out = CACHE / f"{h}.mp3"
    if out.exists():
        return out, False
    bd = "----sarutan" + h
    parts = []
    for name, val in (("model_id", STS_MODEL), ("voice_settings", json.dumps({"stability": 0.5, "similarity_boost": 0.9}))):
        parts.append(f'--{bd}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{val}\r\n'.encode())
    parts.append(f'--{bd}\r\nContent-Disposition: form-data; name="audio"; filename="src.mp3"\r\nContent-Type: audio/mpeg\r\n\r\n'.encode() + data + b"\r\n")
    parts.append(f"--{bd}--\r\n".encode())
    req = urllib.request.Request(
        STS_API.format(voice=voice), data=b"".join(parts),
        headers={"xi-api-key": KEY_FILE.read_text().strip(), "Content-Type": f"multipart/form-data; boundary={bd}"})
    try:
        out.write_bytes(urllib.request.urlopen(req, timeout=180).read())
    except urllib.error.HTTPError as e:
        sys.exit(f"声を変えられなかった（HTTP {e.code}）")
    return out, True


def synth(voice, text, take, model=None):
    model = model or MODEL
    CACHE.mkdir(exist_ok=True)
    h = hashlib.sha1(f"{voice}|{model}|{text}|{take}".encode()).hexdigest()[:16]
    out = CACHE / f"{h}.mp3"
    if out.exists():
        return out, 0
    body = {"text": text, "model_id": model,
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.8}}
    if model == MODEL:
        body["language_code"] = "en"
    req = urllib.request.Request(
        API.format(voice=voice), data=json.dumps(body).encode(),
        headers={"xi-api-key": KEY_FILE.read_text().strip(), "Content-Type": "application/json"})
    try:
        out.write_bytes(urllib.request.urlopen(req, timeout=120).read())
    except urllib.error.HTTPError as e:
        sys.exit(f"声を作れなかった（HTTP {e.code}）: {text!r}")
    return out, len(text)


def finish(src, dst, tempo):
    """前後の無音を切り、音量をそろえ、モノラル 64kbps にする。"""
    trim = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05"
    af = f"{trim},areverse,{trim},areverse,atempo={tempo},loudnorm=I=-18:TP=-1.5:LRA=11,apad=pad_dur=0.12"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-af", af,
                    "-ac", "1", "-ar", "44100", "-b:a", "64k", str(dst)], check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True, choices=["f", "m"])
    ap.add_argument("--voice", required=True)
    ap.add_argument("--only", help="単語:w か 単語:ex（例 explore:ex）")
    ap.add_argument("--take", type=int, default=0, help="録り直すときに番号を変える")
    ap.add_argument("--via", help="お手本にする声の voice_id（英語の読み方はこの声、声の色は --voice）")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    jobs = []
    for wid, word, ex in words():
        jobs.append((wid, "w", word.capitalize() + "."))
        jobs.append((wid, "ex", ex))
    if a.only:
        jobs = [j for j in jobs if f"{j[0]}:{j[1]}" == a.only]
        if not jobs:
            sys.exit(f"見つからない: {a.only}")
    if a.dry:
        print(f"{len(jobs)} 本・{sum(len(j[2]) for j in jobs)} 文字")
        return
    used = 0
    for wid, kind, text in jobs:
        take = a.take or TAKES.get(a.label, {}).get(f"{wid}:{kind}", 0)
        if a.via:
            base, n = synth(a.via, text, take, VIA_MODEL)
            src, _ = convert(a.voice, base, take)
        else:
            src, n = synth(a.voice, text, take)
        used += n
        dst = ASSETS / f"voice-{a.label}-{wid}-{kind}.mp3"
        finish(src, dst, TEMPO[kind])
        print(f"{dst.name}: {dst.stat().st_size // 1024} KB（{'新しく作った' if n else '控えから'}）")
    print(f"使った文字数: {used}" + ("（このほかに、声の変換は音声の長さに応じて残りを使う）" if a.via else ""))


if __name__ == "__main__":
    main()
