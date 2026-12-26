"""Manual test client: speak text, save audio, print viseme timeline.

Usage (from repo root):
    uv run --project backend python tests/backend/speak_client.py "Hello, world!"
    uv run --project backend python tests/backend/speak_client.py --voice am_adam --out out.wav "..."
"""

from __future__ import annotations

import argparse
import asyncio
import json
import wave

from websockets.asyncio.client import connect


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("text")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--voice", default="am_adam")
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--out", default="tts_test_output.wav")
    args = ap.parse_args()

    url = f"ws://{args.host}:{args.port}"
    chunks: list[bytes] = []
    sample_rate = 24000
    async with connect(url) as ws:
        await ws.send(json.dumps({
            "type": "speak", "id": "test-1", "text": args.text,
            "voice": args.voice, "speed": args.speed}))
        while True:
            message = await ws.recv()
            if isinstance(message, (bytes, bytearray)):
                chunks.append(bytes(message))
                continue
            msg = json.loads(message)
            if msg["type"] == "segment":
                sample_rate = msg["sample_rate"]
                print(f"segment {msg['segment']}: {msg['duration']:.2f}s, "
                      f"{len(msg['visemes'])} visemes")
                for v in msg["visemes"]:
                    print(f"    {v['v']:>3} {v['t0']:6.3f} -> {v['t1']:6.3f}")
            elif msg["type"] == "end":
                print(f"end: {msg['segments']} segments, "
                      f"{msg['audio_seconds']:.2f}s audio")
                break
            elif msg["type"] == "error":
                print(f"ERROR: {msg['message']}")
                return

    with wave.open(args.out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"".join(chunks))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
