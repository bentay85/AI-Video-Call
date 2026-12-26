# talking-avatar

A Windows desktop app (Godot 4.7) with a talking 3D avatar you have a
real-time voice conversation with. Speak (or type); **Nemotron**
speech-to-text writes down what you say, **Qwen4-35B-A3B** answers and can see
your screen or webcam, **Kokoro** TTS speaks the reply and the avatar lipsyncs
it. Everything runs locally on your GPU.

```
mic ─► Silero VAD ─► Nemotron speech-to-text ─► Qwen4 (llama-server, text + image in)
            backend (Python)      ┌─────────────────┘ streamed reply
                                  ▼
                   Kokoro TTS ─► PCM audio + viseme timings ─► Godot: playback + lipsync
```

What it does and why lives in [`REQUIREMENTS.md`](REQUIREMENTS.md); how the
project is worked on lives in [`CLAUDE.md`](CLAUDE.md). The reasons
behind the main choices are under [Design decisions](#design-decisions).

## Layout

| Path        | What it is |
|-------------|------------|
| `scenes/`, `scripts/` | Godot client: UI, avatar framing/lipsync/idle, audio playback, settings, process supervisor. |
| `assets/`   | The two avatars (`man_v2.vrm`, `woman_v2.vrm`); the app icon and button icons in `icons/`. |
| `addons/`   | Vendored [godot-vrm](https://github.com/V-Sekai/godot-vrm) + MToon shader. |
| `backend/`      | The Python backend (uv project): Kokoro TTS, microphone + VAD, Nemotron speech-to-text, LLM client, desktop/webcam capture, one WebSocket server. |
| `tests/run_tests.ps1` | Runs the whole suite. |
| `tests/godot/` | Headless Godot tests, their mock client and HTTP stubs. |
| `tests/backend/` | Python tests of the backend, and `speak_client.py` to try it by hand. |
| `requirements.json` | What the Setup page checks and downloads. |
| `models/`, `bin/` | Model weights; llama.cpp and speech-to-text binaries (**gitignored**, see Setup). |
| `logs/`, `settings.json` | Run logs, with the pid files in `logs/run/`, and user settings (all gitignored). |

## Setup

You need a 64-bit Windows PC with an NVIDIA graphics card with 16 GB of memory
(tested on an RTX 4060 Ti), 32 GB of RAM or more (the model needs about 23 GB of
it) and 30 GB of free disk space for the downloads.

Three things you install yourself; the app downloads the rest.

### 1. NVIDIA driver, CUDA and cuDNN

1. **Driver**: version 621.24 or newer, from
   [nvidia.com/drivers](https://www.nvidia.com/drivers).
2. **CUDA Toolkit 13** (tested with 13.5), from
   [developer.nvidia.com/cuda-downloads](https://developer.nvidia.com/cuda-downloads).
3. **cuDNN 9 for CUDA 13** (tested with 9.28), from
   [developer.nvidia.com/cudnn-downloads](https://developer.nvidia.com/cudnn-downloads).
4. **Check the PATH.** Windows must find `cublasLt64_13.dll` (CUDA) and
   `cudnn64_9.dll` (cuDNN). In a new PowerShell window:

   ```powershell
   where.exe cublasLt64_13.dll cudnn64_9.dll
   ```

   If one is missing, press Win+R, run `sysdm.cpl`, open **Advanced** >
   **Environment Variables** and add its folder to **Path**. With the versions
   above and the default locations these are:

   ```
   C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.5\bin\x64
   C:\Program Files\NVIDIA\CUDNN\v9.28\bin\13.5\x64
   ```

   Restart Godot after a change: programs that are already open keep the old
   PATH.

CUDA and cuDNN are for Kokoro (the voice) and Silero (noticing speech). Without
them the app still works, but both run on the processor and replies start
later. Qwen4 and Nemotron bring their own CUDA files.

### 2. Godot and the project

1. Download **Godot 4.7.2**, the standard version (not .NET), from the
   [Godot archive](https://godotengine.org/download/archive/4.7.2-stable/).
   There is no installer: unpack the zip anywhere.
2. Get this project's folder. It can be anywhere, but choose the place before
   the downloads: the Python packages have to be set up again after a move.
3. Start Godot, choose **Import** and pick `project.godot` in that folder. The
   first time, Godot takes a moment to import the avatars.

**There are no addons to download.** godot-vrm and the MToon shader are in
`addons/` and already switched on.

### 3. Let the app download the rest

Press **F5** (Run Project) in Godot. The **Setup** page opens and lists every
dependency and model with a light: red = not downloaded, yellow = downloaded
but not the latest (the version this app was tested with), green = ready.
Press **Download all** (about 24 GB). It gets:

- [uv](https://docs.astral.sh/uv/), and with it Python and the backend's
  packages; you do not need to install Python
- llama.cpp and the speech-to-text runtime
- all the models below

A download that was stopped goes on where it was. Everything goes into the
project folder, except Python itself and the package cache, which uv keeps in
your user folder. The driver and CUDA have a light, too, but their button only
opens NVIDIA's website. Rest the mouse on an item to see where it comes from and
where it goes; its license is one click away. The list, with pinned versions and
checksums, is [`requirements.json`](requirements.json).

When everything is green the models load by themselves, and **Start Video Call**
lights up.

| Model | Job | Runs on |
|---|---|---|
| Qwen4-35B-A3B UD-IQ1_S (`models/Qwen4-35B-A3B/`) | understands text and pictures, answers | GPU, its 11 GB engram in RAM |
| Nemotron Speech Streaming EN 0.6B (`models/nemotron-stt/`) | speech-to-text (English) | GPU |
| Kokoro 82M, fp32 (`models/kokoro/`) | text-to-speech | GPU |
| Silero VAD 6.3 (`models/silero-vad/`) | notices when you speak | GPU |

Together they peak at about 13.7 GB of VRAM; the budget is in
[`REQUIREMENTS.md`](REQUIREMENTS.md).

## Running

Press **F5** in Godot, or start it without the editor, from the project folder
(with your own path to Godot):

```powershell
& "D:\Godot\Godot_v4.7.2-stable_win64.exe" --path .
```

The **Setup** page loads the models by itself once everything is there: it
starts the backend and llama-server, which load everything into VRAM. Then
press **Start Video Call** to open the **Chat** page. Closing the app stops both
services (VRAM is released). A service you already started is adopted instead
of started twice. The app protects llama-server with a new random key at every
start; to share one that you start yourself, set the same `LLAMA_API_KEY` in the
environment of both. Each model's row then says where it really runs (graphics
card, processor or RAM), and a model that fell back to the processor is marked.

- On the Setup page choose how to join: your name, muted or not, with or
  without your camera, and which camera, microphone and speakers to use.
  Nothing has to be loaded for that. If loading fails, the start button reads
  **Try again**. Your name and which camera are
  remembered, the rest is for this run only.
- **Avatar** on the same page: **Name** is what the avatar is called (John or
  Jane until you change it), **Gender** picks the male or female avatar, and
  **Voice** lists matching American and British voices. All stay for the whole call; to change
  them, end the call.
- The microphone is on: just talk, and the avatar answers. **Mute** (in the bar
  at the bottom) closes the microphone.
  Talking over it interrupts it. **Wear headphones**: there is no echo
  cancellation.
- **Transcript** shows or hides the conversation in writing and a text box,
  which works with the microphone open or not. Send with the arrow button or
  Enter. Drag the panel's left edge to change its width. Drop an
  image on the window to attach it to your next message; it stays until the
  avatar has answered.
- **Camera** and **Share screen** let the avatar see you or the whole monitor
  the app is on. To share one window only, choose it under **Settings** >
  **General** > **Share** first. Windows lying over it are not in the picture,
  but it must not be minimised. The picture is taken while you speak, the camera's also when
  you send a typed message. With both on it sees the screen.
  While you share, the app is a small
  window that stays on top and is not in the pictures; **Stop sharing** brings
  the full window back.
- **End call** goes back to the Setup page with the models still loaded; the
  next call is a new conversation.
- **Settings** opens a box on both pages, with a page for each model: Qwen4
  (system prompt, sampling), Nemotron (graphics card or processor,
  punctuation), Kokoro (speaking speed) and Silero (when you count as speaking,
  and as done), and one to switch on logs. In a call it also has your name, microphone and speakers,
  and what to share.
- **System prompt** (in the settings, under Qwen4) says who the avatar is; its
  name is added by itself. Edit it and press **Update**; the next turn uses it.
- Settings are explained in their tooltips and saved to
  `settings.json`; microphone and speakers always start on the system
  default.

Backend alone (debugging): `uv run --project backend backend`
(`ws://127.0.0.1:8765`), then `uv run --project backend python tests/backend/speak_client.py "Hello"`.

Backend environment variables: `TTS_MODEL`, `TTS_VOICES` (model paths),
`TTS_HOST` (default `127.0.0.1`; keep it loopback), `TTS_PORT` (8765),
`ONNX_PROVIDER` (force e.g. `CPUExecutionProvider`), `STT_DEVICE` (`cpu` moves
speech-to-text off the GPU), `TALKAVATAR_LOGS` (`0` = no log file; the app sets
it from its settings). `TALKAVATAR_NO_SPAWN=1`
stops the app from starting the services.

## Building the exe

The app exports to one exe of about 160 MB. In Godot, install the export
templates once (**Editor** > **Manage Export Templates**, version 4.7.2), then
from the project folder:

```powershell
New-Item -ItemType Directory -Force build; & "D:\Godot\Godot_v4.7.2-stable_win64_console.exe" --headless --path . --export-release Windows
```

This writes `build/AI Video Call.exe`. Avatars, backend source and the list of
requirements are inside; the models are not, because Windows starts no exe over
4 GB. Put the exe in a folder of its own (not Program Files, which it cannot
write to) and start it: it unpacks the backend beside itself, and its Setup page
downloads the rest (about 24 GB) there. Whoever uses it needs neither Godot nor
Python, but does need NVIDIA's driver, and CUDA and cuDNN for fast speech.
The exe is not signed, so Windows may warn about it at the first start.

## Design decisions

The goal behind most of these is a natural conversation: people leave about
0.2 s between turns, and a pause of more than 2 s begins to feel wrong. The
app answers in about 0.8 s. Numbers here were measured on an RTX 4060 Ti 16 GB;
[`REQUIREMENTS.md`](REQUIREMENTS.md) has the exact behavior.

### Answering quickly

**A picture every second while you speak, not one when you stop.** Qwen4 needs
time to read a picture. Taking it at the end of your turn put all of that into
the silence before the reply. Now the reading happens while you are still
talking. What the model gets is still one recent picture, not a video: each
one replaces the one before, and only the latest is used for the answer.

| Average | One picture at the end | One every second |
|---|---|---|
| Camera: until the avatar speaks | 1.43 s | 0.89 s |
| Shared screen: until the avatar speaks | 2.06 s | 0.76 s |

(17 turns before, 5 after. The pause that ends a turn went from 0.5 to 0.2 s
at the same time, so 0.3 s of the gain comes from that.)

The price is GPU work for pictures that are never used, and an answer about
what was visible up to a second or so before you stopped. That is why pictures are only
read while you speak or type, and no new one is started once you pause: it
would be in the way of the reply.

**The picture is a message of its own, in front of your words.** llama-server
can continue this model only from the start of the last message. With picture
and words in one message, it read the picture again although it already had it.
The note that says what the picture is ("the user, from their webcam") stands
before the picture: next to the words, the model claimed to see nothing in 5
of 60 tries, this way in none.

**Only the latest picture is kept.** The model gets the last 6 turns as text,
with a note where a picture was. Old pictures would fill the context of 8,192
tokens.

**Pictures have 0.5 megapixels.** Fewer pixels are read faster. Small text on
a shared screen may need more: **Picture size** under Qwen4 in the settings.

**A dropped image stops the camera and screen pictures** until the avatar
answers it. You are asking about that image, and a newer picture would replace
it. It is not used up by a pause in mid-sentence, a cough or a failed reply.

**The conversation is read ahead, too.** While you speak or type, the model
reads what was said so far, so only your new words are left. It also keeps the
GPU awake, which slows down after a second or two without work.

**0.2 s of silence ends your turn.** Every reply waits for this. A short wait
can cut in when you pause to think, but nothing is lost: talk on, and the
first half goes to the model together with the rest. The pause can be
made longer under Silero in the settings.

**Speech starts with the first sentence.** Kokoro gets every sentence as soon
as it is complete, while Qwen4 writes the next one. Whole sentences, because
Kokoro needs them for a natural melody. The model is asked for a short first one.

**Speech goes first on the GPU.** Qwen4 kept the GPU so busy that a sentence
took Kokoro 1.05 s. With llama-server in Windows' lowest GPU priority it takes
0.2 s, and Qwen4 writes only 5% slower.

### Models

**Separate models instead of one that does everything.** Qwen4 sees pictures
but takes no audio, so Nemotron writes down what you say (about 20 ms). The
parts can be tuned and replaced one by one.

**Kokoro for the voice.** It reports when each sound is spoken, which is what
drives the mouth, and it is small and fast. More expressive voices exist; they
would need a second model to find those times.

**Everything on the GPU except the Qwen4 engram.** At 11 GB the engram does
not fit beside the rest in 16 GB. Silero would run
as well on the processor; it is on the GPU to keep to that one exception.

**Only American and British voices.** Kokoro's other voices read English by
the spelling rules of their own language and mispronounce it.

### Privacy and safety

**Everything runs on your PC.** What you say, your camera and your screen are not
sent to any online service. Camera and screen sharing are off when a call starts,
unless you switch the camera on yourself on the Setup page. Logs, which contain
the conversation, are only written if you ask for them.

**Both services accept connections from this PC only.** Web pages in your browser
could still reach them, so the backend refuses connections from
web pages and llama-server needs a key that is new at every start.

## Testing

```powershell
powershell -ExecutionPolicy Bypass -File tests/run_tests.ps1
```

Runs the backend pytest suite (real models on the GPU included), every
headless Godot test in `tests/godot/`, the live backend and
llama-server tests, and the whole app holding a conversation; one PASS/FAIL line each, full output per test in
`logs/test/`. `-NoLive` skips the live tests, `-Only <name>` runs a subset,
`-NoWindow` skips the one that opens the app briefly, `-List` shows what would run.
The last line says whether it was the full suite.
Live tests are skipped while the app is running (they need ports 8765/8080).

## Troubleshooting

**Logs are off by default.** Switch on **Write logs** in the settings, on the
page **Logs**, restart the app and repeat what went wrong. They contain what you
and the avatar say, so read them before you send them to anyone.

Logs are in `logs/`, only those of the latest start of the app: `godot-*.log` (app and
supervisor), `tts-*.log` (backend, including one `TIMING` line per turn),
`llama-server-*.log`. Test runs write `test-*` logs instead. Copy a log you
want to keep before you start the app again.

- **No speech, or "the speech service does not work"**: look for `Supervisor:` lines in the newest
  `godot-*.log` (missing files, spawn failures) and for `listening on` in
  the newest `tts-*.log`.
- **The avatar's mouth moves but there is no sound**: pick another Audio
  output.
- **VRAM still in use after a crash**: the next start reaps the old
  processes (pid files in `logs/run/`).
- **Silent audio for some voices**: use the fp32 Kokoro model.

## Credits

- Avatars: "Nova" and "Ember" by [VTubeMe](https://vtubeme.com),
  from its [free VRM avatars](https://vtubeme.com/free-vrm-avatars), licensed
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Changed: the mouth
  shapes were renamed for lipsync.
- [godot-vrm](https://github.com/V-Sekai/godot-vrm) and
  [Godot MToon shader](https://github.com/V-Sekai/Godot-MToon-Shader).
- TTS: [Kokoro-82M](https://github.com/thewh1teagle/kokoro-onnx) (ONNX).
- LLM: Qwen4-35B-A3B, UD-IQ1_S GGUF from
  [unsloth/Qwen4-35B-A3B-GGUF](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF).
- Speech-to-text: [Nemotron Speech Streaming EN 0.6B](https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b)
  (NVIDIA Open Model License), run by
  [NeMo-Speech.cpp](https://github.com/NVIDIA/NeMo-Speech.cpp) (Apache-2.0).
- LLM server: [llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT).
- VAD: [Silero VAD](https://github.com/snakers4/silero-vad) 6.3 ONNX model (MIT).

## License

This project's own code is under the [MIT License](LICENSE). The avatars, the
addons in `addons/` and everything the app downloads keep their own licenses;
see [Credits](#credits) and the license links on the Setup page.
