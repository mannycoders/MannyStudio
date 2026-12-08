import json
import math
import os
import shutil
import sys
import wave
from importlib.util import find_spec
from pathlib import Path

from .media_providers import WORKSPACE, command
from .providers import ProviderError

FPS = 24
FORMATS = {"horizontal": (16, 9), "vertical": (9, 16), "square": (1, 1)}
VARIANTS = ("m1", "f2", "m3", "f3", "m4", "f4", "m5", "f5")


def dimensions(layout, size):
    x, y = FORMATS[layout]
    return size * x // min(x, y), size * y // min(x, y)


class LocalSpeech:
    name = "espeak"
    model = "eSpeak NG"

    def binary(self):
        directory = WORKSPACE / ".manny" / "tools" / "espeak"
        for name in ("espeak-ng.exe", "espeak-ng"):
            found = next(directory.rglob(name), None)
            if found:
                return str(found)
        return shutil.which("espeak-ng")

    @property
    def configured(self):
        return bool(self.binary())

    def check(self):
        if not self.configured:
            raise ProviderError("unconfigured", "Install eSpeak NG or place it in .manny/tools/espeak.", 60)

    def render(self, lines, language, output):
        self.synthesize(lines, language, output)
        return self.combine(lines, output)

    def synthesize(self, lines, language, output):
        self.check()
        binary = self.binary()
        args = [binary]
        if (Path(binary).parent / "espeak-ng-data").is_dir():
            args.append("--path=" + str(Path(binary).parent))
        for i, line in enumerate(lines):
            script = output.with_name(f"line-{i}.txt")
            script.write_text(line["text"], encoding="utf-8")
            spoken = output.with_name(f"line-{i}.wav")
            voice = ("en-us" if language == "en" else "hi") + "+" + line["variant"]
            command(args + ["-b", "1", "-v", voice, "-s", str(line["rate"]),
                            "-p", str(line["pitch"]), "-w", str(spoken), "-f", str(script)])

    def combine(self, lines, output):
        cues = []
        frames = 0
        with wave.open(str(output), "wb") as audio:
            for i, line in enumerate(lines):
                spoken = output.with_name(f"line-{i}.wav")
                with wave.open(str(spoken), "rb") as part:
                    if i == 0:
                        audio.setparams(part.getparams())
                        rate = part.getframerate()
                        frame_bytes = part.getnchannels() * part.getsampwidth()
                    if part.getframerate() != rate or part.getnchannels() * part.getsampwidth() != frame_bytes:
                        raise ValueError("Speech lines use inconsistent PCM settings.")
                    silence = round(rate * (0.14 if i else 0.10))
                    audio.writeframes(b"\x00" * silence * frame_bytes)
                    frames += silence
                    count = part.getnframes()
                    if count <= 0:
                        raise ValueError("The speech engine returned an empty line.")
                    cues.append({"start": round(frames * 1000 / rate), "end": round((frames + count) * 1000 / rate),
                                 "speaker": line["speaker"], "text": line["text"]})
                    audio.writeframes(part.readframes(count))
                    frames += count
            tail = round(rate * 0.3)
            audio.writeframes(b"\x00" * tail * frame_bytes)
            frames += tail
        return {"samples": frames, "rate": rate, "cues": cues}


class PiperSpeech(LocalSpeech):
    name = "piper"
    model = "Piper CPU neural narration"

    def voice_path(self, language):
        filename = {"en": "en_US-ryan-medium.onnx", "hi": "hi_IN-priyamvada-medium.onnx"}[language]
        path = WORKSPACE / ".manny" / "tools" / "piper" / language / filename
        if find_spec("piper_tts") and path.is_file() and path.with_suffix(".onnx.json").is_file():
            return path
        return None

    @property
    def configured(self):
        return any(self.voice_path(lang) for lang in ("en", "hi"))

    def check(self):
        if not self.configured:
            raise ProviderError("unconfigured", "Install Piper and a workspace voice model.", 60)

    def synthesize(self, lines, language, output):
        voice = self.voice_path(language)
        if voice is None:
            raise ProviderError("unconfigured", "The Piper voice for this language is missing.", 60)
        manifest = output.with_name("speech.json")
        manifest.write_text(json.dumps(lines, ensure_ascii=False), encoding="utf-8")
        command([sys.executable, "-m", "manny_studio.piper_worker", str(voice), str(manifest), str(output)])


def render_segment(binary, source, speech, options, timing, output):
    frames = options.get("frames") or max(FPS * 2, math.ceil(timing["samples"] * FPS / timing["rate"]))
    seconds = frames / FPS
    width, height = dimensions(options["layout"], options["size"])
    framing = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
               f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1")
    if source.mime.startswith("image/"):
        trajectory = f"1+0.09*on/{frames}" if options.get("motion") != "pull_back" else f"1+0.09*(1-on/{frames})"
        motion = (f"zoompan=z='{trajectory}':x='iw/2-iw/zoom/2':"
                  f"y='ih/2-ih/zoom/2':d={frames}:s={width}x{height}:fps={FPS}")
        filters = f"{framing},{motion}"
    else:
        filters = f"{framing},fps={FPS},tpad=stop_mode=clone:stop_duration={seconds:.6f}"
    fade = 0.20 if options["transition"] == "fade" else 0
    if fade:
        filters += f",fade=t=in:d={fade},fade=t=out:st={seconds-fade:.6f}:d={fade}"
    command([binary, "-nostdin", "-y", "-filter_threads", "2", "-protocol_whitelist", "file",
             "-i", str(source.path), "-i", str(speech.path), "-map", "0:v:0", "-map", "1:a:0", "-vf", filters,
             "-af", "apad", "-t", f"{seconds:.6f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
             "-threads", "2", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000",
             "-map_metadata", "0", "-movflags", "+faststart+use_metadata_tags", str(output)])
    return {"frames": frames}


def fit_speech(binary, output, timing, frames):
    limit = int(frames * timing["rate"] / FPS)
    if timing["samples"] <= limit:
        return timing
    if not binary:
        raise ProviderError("unconfigured", "FFmpeg is required to fit narration to the requested duration.", 60)
    ratio = timing["samples"] / limit * 1.04
    factors = []
    while ratio > 2:
        factors.append(2)
        ratio /= 2
    factors.append(ratio)
    filters = ",".join(f"atempo={item:.6f}" for item in factors) + f",atrim=end_sample={limit}"
    fitted = output.with_name("fitted.wav")
    command([binary, "-nostdin", "-y", "-i", str(output), "-af", filters, str(fitted)])
    with wave.open(str(fitted), "rb") as audio:
        samples = audio.getnframes()
    scale = samples / timing["samples"]
    cues = [{**cue, "start": round(cue["start"] * scale), "end": round(cue["end"] * scale)}
            for cue in timing["cues"]]
    os.replace(fitted, output)
    return {**timing, "samples": samples, "cues": cues}


def stamp(milliseconds):
    seconds, ms = divmod(milliseconds, 1000)
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:02}:{minute:02}:{sec:02},{ms:03}"


def assemble_tracks(scenes, scratch):
    cues = []
    elapsed = 0
    concat = ["ffconcat version 1.0"]
    with wave.open(str(scratch / "narration.wav"), "wb") as audio:
        for i, (video, speech, frames, timing) in enumerate(scenes):
            target = scratch / f"scene-{i:02}.mp4"
            try:
                os.link(video.path, target)
            except OSError:
                shutil.copyfile(video.path, target)
            concat.extend((f"file '{target.name}'", f"duration {frames/FPS:.9f}"))
            with wave.open(str(speech.path), "rb") as source:
                if i == 0:
                    audio.setparams(source.getparams())
                    rate = source.getframerate()
                    frame_bytes = source.getnchannels() * source.getsampwidth()
                if source.getframerate() != rate or source.getnchannels() * source.getsampwidth() != frame_bytes:
                    raise ValueError("Scene speech assets use inconsistent PCM settings.")
                sample_count = source.getnframes()
                span = round((elapsed + frames) * rate / FPS) - round(elapsed * rate / FPS)
                if sample_count > span:
                    raise ValueError("A segment is shorter than its narration.")
                audio.writeframes(source.readframes(sample_count))
                audio.writeframes(b"\x00" * (span - sample_count) * frame_bytes)
            for cue in timing["cues"]:
                text = cue["text"].replace("-->", "→")
                if cue["speaker"].casefold() != "narrator":
                    text = cue["speaker"] + ": " + text
                start = stamp(round(elapsed * 1000 / FPS) + cue["start"])
                end = stamp(round(elapsed * 1000 / FPS) + cue["end"])
                cues.append(f"{len(cues)+1}\n{start} --> {end}\n{text}\n\n")
            elapsed += frames
    subtitle = "".join(cues)
    (scratch / "subtitles.srt").write_text(subtitle, encoding="utf-8")
    (scratch / "scenes.txt").write_text("\n".join(concat) + "\n", encoding="utf-8")
    return elapsed, subtitle


def render_export(binary, scenes, music, effect, options, scratch, output):
    frames, subtitle = assemble_tracks(scenes, scratch)
    duration = frames / FPS
    captions = bool(subtitle) and options.get("subtitles", True)
    args = [binary, "-nostdin", "-y", "-f", "concat", "-safe", "1", "-i", str(scratch / "scenes.txt"),
            "-i", str(scratch / "narration.wav")]
    if captions:
        args += ["-f", "srt", "-i", str(scratch / "subtitles.srt")]
    speech_chain = "[1:a]aresample=48000,highpass=f=75,acompressor=threshold=0.14:ratio=2.4:attack=10:release=120,loudnorm=I=-16:TP=-1.5:LRA=11"
    if music:
        filters = [f"{speech_chain},asplit=2[speech][speech_sc]"]
    else:
        filters = [f"{speech_chain}[speech]"]
    mix = ["[speech]"]
    credits = ["AI-generated source clips: CogVideoX-Flash (noncommercial)"] if options.get("cogvideo_source") else []
    stream = 3 if captions else 2
    if music:
        if isinstance(music, str):
            args += ["-f", "lavfi", "-i", "aevalsrc=0.36*sin(2*PI*110*t)*(0.6+0.4*sin(2*PI*0.3*t))+"
                     "0.2*sin(2*PI*165*t)+0.15*sin(2*PI*220*t):s=48000"]
            credits.append("Manny Studio original synthesized bed (CC0)")
        else:
            args += ["-stream_loop", "-1", "-protocol_whitelist", "file", "-i", str(music.path)]
            credits.append(music.label)
        filters.append(f"[{stream}:a]aresample=48000,volume=0.14,atrim=duration={duration:.6f},"
                       f"afade=t=out:st={max(0,duration-0.5):.6f}:d=0.5[bed_raw]")
        filters.append("[bed_raw][speech_sc]sidechaincompress=threshold=0.04:ratio=4:attack=25:release=250[bed]")
        mix.append("[bed]")
        stream += 1
    if effect:
        if isinstance(effect, str):
            args += ["-f", "lavfi", "-i", "sine=frequency=520:duration=0.22:sample_rate=48000"]
            credits.append("Manny Studio original synthesized signal cue (CC0)")
        else:
            args += ["-protocol_whitelist", "file", "-i", str(effect.path)]
            credits.append(effect.label)
        starts = [f"cue{i}" for i in range(len(scenes))]
        effects = len(starts)
        split = f",asplit={effects}" if effects > 1 else ""
        filters.append(f"[{stream}:a]aresample=48000,atrim=duration=0.65,volume=0.12{split}"
                       + "".join(f"[{label}]" for label in starts))
        position = 0
        for i, (_, _, length, _) in enumerate(scenes):
            filters.append(f"[{starts[i]}]adelay={round(position*1000/FPS)}:all=1[fx{i}]")
            mix.append(f"[fx{i}]")
            position += length
    filters.append("".join(mix) + f"amix=inputs={len(mix)}:duration=first:normalize=0,alimiter=limit=0.95:latency=1[mix]")
    fps = options.get("fps", FPS)
    video = ["-c:v", "copy"] if fps == FPS else ["-vf", f"fps={fps}", "-c:v", "libx264", "-preset", "veryfast", "-threads", "2"]
    caption_args = ["-map", "2:s:0", "-c:s", "mov_text", "-metadata:s:s:0",
                    "language=" + ("hin" if options["language"] == "hi" else "eng")] if captions else []
    command(args + ["-filter_complex_threads", "2", "-filter_complex", ";".join(filters),
                    "-map", "0:v:0", "-map", "[mix]", *video, "-c:a", "aac", *caption_args,
                    "-metadata", "comment=" + " | ".join(credits), "-t", f"{duration:.6f}",
                    "-movflags", "+faststart+use_metadata_tags", str(output)], timeout=max(300, duration / 3))
    details = {"frames": frames, "fps": fps, "credits": credits}
    if options.get("quality_check"):
        span = ["-t", "30"] if duration > 600 else []
        command([binary, "-nostdin", "-v", "error", "-xerror", "-threads", "2", "-i", str(output), *span,
                 "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"])
        details["quality_check"] = "Opening audio and video sampled" if span else "Video and audio decoded"
        if captions:
            command([binary, "-nostdin", "-y", "-i", str(output), "-map", "0:s:0", str(scratch / "checked.srt")])
            checked = (scratch / "checked.srt").read_text(encoding="utf-8")
            if not subtitle or checked.count(" --> ") != subtitle.count(" --> "):
                raise ValueError("Final subtitle verification failed.")
            details["quality_check"] += "; embedded subtitle cue count verified."
    return details, subtitle if captions else None
