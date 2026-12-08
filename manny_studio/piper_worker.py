"""Render one local narration job in an isolated CPU process."""
import json
import sys
import wave
from pathlib import Path

from piper_tts import PiperVoice, SynthesisConfig


def main():
    model, manifest, output = map(Path, sys.argv[1:])
    voice = PiperVoice.load(model, use_cuda=False)
    lines = json.loads(manifest.read_text(encoding="utf-8"))
    for index, line in enumerate(lines):
        with wave.open(str(output.with_name(f"line-{index}.wav")), "wb") as audio:
            voice.synthesize_wav(line["text"], audio,
                                 syn_config=SynthesisConfig(length_scale=155 / line["rate"]))


if __name__ == "__main__":
    main()
