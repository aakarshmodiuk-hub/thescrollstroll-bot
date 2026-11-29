"""Join one episode's Flow clips, burn in captions, export a vertical MP4."""
import json, subprocess, sys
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

clips = [folder / f"{i}.mp4" for i in range(1, len(config["clips"]) + 1)]
missing = [c.name for c in clips if not c.exists()]
if missing:
    sys.exit(f"Missing clips in {folder}: {', '.join(missing)}")

def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
        check=True, capture_output=True, text=True)
    streams = json.loads(result.stdout)["streams"]
    video = next(s for s in streams if s["codec_type"] == "video")
    has_audio = any(s["codec_type"] == "audio" for s in streams)
    return float(video["duration"]), has_audio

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

filters.append(f"{labels}concat=n={len(clips)}:v=1:a=1[joined][audio]")
filters.append("[joined]ass=captions.ass[video]")
final = out_dir / f"room914_{episode}.mp4"
subprocess.run(
    ["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(filters),
     "-map", "[video]", "-map", "[audio]",
     "-c:v", "libx264", "-preset", "medium", "-crf", "20",
     "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(final)],
    check=True, cwd=out_dir)
print(f"Done: {final} ({offset:.1f} seconds)")
