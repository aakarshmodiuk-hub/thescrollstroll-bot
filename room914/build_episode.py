"""Join one episode's Flow clips, burn in captions, export a vertical MP4."""
import json, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
episode = sys.argv[1].strip()
folder = ROOT / "episodes" / episode
out_dir = ROOT / "output"
out_dir.mkdir(exist_ok=True)

captions_file = folder / "captions.json"
if not captions_file.exists():
    sys.exit(f"Missing {captions_file}")
config = json.loads(captions_file.read_text(encoding="utf-8"))

# Any file names work: clips play in number order (1,2,3,4 or 21,22,23,24).
def number_order(path):
    return [(0, int(part), "") if part.isdigit() else (1, 0, part)
            for part in re.split(r"(\d+)", path.stem.lower()) if part]

clips = sorted((p for p in folder.glob("*") if p.suffix.lower() == ".mp4"),
               key=number_order)
needed = len(config["clips"])
if len(clips) != needed:
    names = ", ".join(p.name for p in clips) or "none"
    sys.exit(f"Need exactly {needed} .mp4 clips in {folder}. Found: {names}")
print("Clip order: " + " -> ".join(p.name for p in clips))

def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
        check=True, capture_output=True, text=True)
    streams = json.loads(result.stdout)["streams"]
    video = next(s for s in streams if s["codec_type"] == "video")
    has_audio = any(s["codec_type"] == "audio" for s in streams)
    return float(video["duration"]), has_audio

def probe_audio(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)], check=True, capture_output=True, text=True)
    return float(result.stdout)

def stamp(seconds):
    cs = round(seconds * 100)
    return f"{cs//360000}:{cs//6000%60:02}:{cs//100%60:02}.{cs%100:02}"

inputs, filters, labels, events = [], [], "", []
offset = 0.0
for i, (clip, captions) in enumerate(zip(clips, config["clips"])):
    length, has_audio = probe(clip)
    inputs += ["-i", str(clip)]
    filters.append(
        f"[{i}:v]scale=1080:1920:force_original_aspect_ratio=decrease,"
        f"pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,"
        f"tpad=stop_mode=clone:stop_duration=1,trim=duration={length},"
        f"setpts=PTS-STARTPTS,format=yuv420p[v{i}]")
    source = f"[{i}:a]" if has_audio else "anullsrc=r=48000:cl=stereo,"
    filters.append(
        f"{source}aresample=48000,aformat=channel_layouts=stereo,apad,"
        f"atrim=duration={length},asetpts=PTS-STARTPTS[a{i}]")
    labels += f"[v{i}][a{i}]"
    # Caption times are counted from the start of each clip.
    for cap in captions:
        start, end = cap["start"], min(cap["end"], length)
        if start < end:
            text = cap["text"].replace("{", "(").replace("}", ")")
            events.append(f"Dialogue: 0,{stamp(offset+start)},"
                          f"{stamp(offset+end)},Cap,,0,0,0,,{text}")
    offset += length

# Optional narration, spoken by the free Kokoro voice and mixed over the clips.
# Change these two values (or set "voice" / "voice_speed" in captions.json).
VOICE = config.get("voice", "af_heart")
SPEED = config.get("voice_speed", 0.92)
pipeline = None
if config.get("narration"):
    import numpy as np
    import soundfile as sf
    from kokoro import KPipeline
    pipeline = KPipeline(lang_code=VOICE[0])
lengths = [probe(c)[0] for c in clips]
voice_filters, voice_labels, windows = [], "", []
for n, line in enumerate(config.get("narration", [])):
    index = line["clip"] - 1
    wav = out_dir / f"narration_{n}.wav"
    chunks = [np.asarray(audio) for _, _, audio in
              pipeline(line["text"], voice=VOICE, speed=SPEED)]
    sf.write(str(wav), np.concatenate(chunks), 24000)
    spoken = probe_audio(wav)
    room = lengths[index] - line["start"] - 0.2
    speed = max(1.0, spoken / room)
    if speed > 1.25:
        sys.exit(f"Narration too long for clip {line['clip']}: {line['text']}")
    start = sum(lengths[:index]) + line["start"]
    windows.append((start, start + spoken / speed))
    position = len(clips) + n
    inputs_extra = ["-i", str(wav)]
    inputs += inputs_extra
    voice_filters.append(
        f"[{position}:a]atempo={speed:.3f},aresample=48000,"
        f"aformat=channel_layouts=stereo,volume=1.3,"
        f"adelay={int(start*1000)}:all=1[n{n}]")
    voice_labels += f"[n{n}]"

# Long lines wrap automatically. MarginV lifts text clear of Instagram's UI.
ass = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,DejaVu Sans,64,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4,2,2,120,160,560,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""" + "\n".join(events) + "\n"
ass_file = out_dir / "captions.ass"
ass_file.write_text(ass, encoding="utf-8")

filters.append(f"{labels}concat=n={len(clips)}:v=1:a=1[joined][original]")
if voice_filters:
    # Turn the clip sound down only while the narrator is speaking.
    during = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in windows)
    filters += voice_filters
    filters.append(f"[original]volume=0.3:enable='{during}'[bed]")
    filters.append(
        f"[bed]{voice_labels}amix=inputs={len(voice_filters)+1}:"
        f"duration=first:normalize=0,alimiter=limit=0.95:level=false[audio]")
else:
    filters.append("[original]anull[audio]")
# Optional background music: put one .mp3 / .wav / .m4a / .mp4 in room914/music/.
audio_out = "[audio]"
music_dir = ROOT / "music"
found = sorted(p for p in music_dir.glob("*")
               if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".mp4"))
music = found[0] if found else None
if not music:
    print(f"::warning::NO BACKGROUND MUSIC: no audio file found in {music_dir}")
if music:
    position = inputs.count("-i")
    inputs += ["-stream_loop", "-1", "-i", str(music)]
    # Music dips under the narrator and during clip 3 (the phone voice).
    quiet = list(windows)
    for q in config.get("music_quiet", [{"clip": 3, "start": 0, "end": 7}]):
        if q["clip"] <= len(lengths):
            begin = sum(lengths[:q["clip"] - 1])
            quiet.append((begin + q["start"],
                          begin + min(q["end"], lengths[q["clip"] - 1])))
    chain = (f"[{position}:a]atrim=duration={offset},asetpts=PTS-STARTPTS,"
             f"loudnorm=I={config.get('music_loudness', -22)}:TP=-3:LRA=7,"
             "aresample=48000,aformat=channel_layouts=stereo")
    if quiet:
        during = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in quiet)
        chain += f",volume=0.6:enable='{during}'"
    chain += (f",afade=t=in:d=1,afade=t=out:st={max(0, offset-1.5):.2f}:d=1.5"
              "[music]")
    filters.append(chain)
    filters.append("[audio][music]amix=inputs=2:duration=first:normalize=0,"
                   "alimiter=limit=0.95:level=false[mixed]")
    audio_out = "[mixed]"
    print(f"Adding background music: {music.name}")

filters.append("[joined]ass=captions.ass[video]")
final = out_dir / f"room914_{episode}.mp4"
subprocess.run(
    ["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(filters),
     "-map", "[video]", "-map", audio_out,
     "-c:v", "libx264", "-preset", "medium", "-crf", "20",
     "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(final)],
    check=True, cwd=out_dir)
print(f"Done: {final} ({offset:.1f} seconds)")
