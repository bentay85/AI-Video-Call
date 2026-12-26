<div align="center">

<img src="assets/icons/icon.svg" width="88" alt="">

# AI Video Call

**Real-time voice and video calls with a talking 3D avatar, running entirely on your own PC.**

[![Release](https://img.shields.io/github/v/release/bentay85/AI-Video-Call?label=release)](https://github.com/bentay85/AI-Video-Call/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
![Platform: Windows](https://img.shields.io/badge/platform-Windows%20x64-0078d4)
![Godot 4.7.2](https://img.shields.io/badge/Godot-4.7.2-478cbf)

[**Download**](https://github.com/bentay85/AI-Video-Call/releases/latest) ·
[Setup](#setup) ·
[Using the app](#using-the-app) ·
[Design decisions](DEVLOG.md#design-decisions) ·
[Troubleshooting](#troubleshooting)

<img src="docs/images/call.png" width="900" alt="A call: the avatar answers a question, with the transcript beside it">

</div>

## Features

- **Natural conversation.** Just talk. The avatar answers in about 0.8 seconds,
  and you can interrupt it.
- **It can see.** Turn on your camera, share your screen or a single window, or
  drop in an image, and talk about it.
- **Accurate lipsync.** The mouth follows the timing of every spoken sound.
- **Private.** What you say, your camera and your screen never leave your PC.
- **Yours to change.** Choose the avatar, its name and voice, and write your own
  system prompt.
- **Easy setup.** One page downloads and checks the models and everything else
  that the app can install by itself.

## How it works

```mermaid
flowchart LR
    mic["Microphone"] --> vad["Silero VAD"]
    vad --> stt["Nemotron<br/>speech-to-text"]
    stt --> llm["Qwen4-35B-A3B<br/>language model"]
    cam["Camera, screen<br/>or image"] --> llm
    llm --> tts["Kokoro<br/>text-to-speech"]
    tts --> avatar["3D avatar<br/>voice and lipsync"]
```

| Model | Job | Runs on |
|---|---|---|
| Silero VAD 6.3 | notices when you speak | GPU |
| Nemotron Speech Streaming EN 0.6B | speech-to-text (English) | GPU |
| Qwen4-35B-A3B UD-IQ1_S | understands text and pictures, answers | GPU, its 11 GB engram in RAM |
| Kokoro 82M, fp32 | text-to-speech | GPU |

Together they peak at about 13.7 GB of graphics memory. The window and the avatar
are made with Godot; a Python backend and llama.cpp run the models.

## Requirements

| What | You need |
|---|---|
| **System** | Windows, 64-bit |
| **Graphics&nbsp;card** | NVIDIA with 16 GB of memory (tested on an RTX 4060 Ti) |
| **RAM** | 32 GB or more (the language model needs about 23 GB of it) |
| **Disk** | 30 GB free |
| **Headphones** | Any. There is no echo cancellation: through speakers, the avatar hears itself and stops talking |
| **Microphone** | Any, also the one in a headset |
| **Internet** | Only for the setup, about 25 GB of downloads |

## Setup

There are two ways to run the app:

| | [Option A: the release](#option-a-download-the-release) | [Option B: from source](#option-b-run-from-source-with-godot) |
|---|---|---|
| **For** | using the app | changing it, or trying the newest code |
| **You install** | NVIDIA driver, CUDA, cuDNN | the same, and Git and Godot |

Steps 1 and 3 are the same for both. You do not need to install Python.

### 1. Install the NVIDIA driver, CUDA and cuDNN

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

   Programs that are already open keep the old PATH: restart the app, or Godot,
   after a change.

> [!NOTE]
> CUDA and cuDNN are for Kokoro (the voice) and Silero (noticing speech). Without
> them the app still works, but both run on the processor and replies start
> later. Qwen4 and Nemotron bring their own CUDA files.

### 2. Get the app

#### Option A: download the release

1. Download **AI.Video.Call.zip** from the
   [latest release](https://github.com/bentay85/AI-Video-Call/releases/latest),
   not one of the "Source code" files.
2. Extract it to where you want to keep it, with 30 GB free. Not in Program
   Files, which the app cannot write to.
3. Start **AI Video Call.exe**. It is not signed, so Windows may warn about an
   unknown publisher: choose **More info** > **Run anyway**.

Go on with [step 3](#3-download-the-models).

#### Option B: run from source with Godot

1. Install [Git](https://git-scm.com/downloads/win).
2. Download **Godot 4.7.2**, the standard version (not .NET), from the
   [Godot archive](https://godotengine.org/download/archive/4.7.2-stable/).
   There is no installer: unpack the zip anywhere.
3. Open PowerShell in the folder that should hold the project, and get the code:

   ```powershell
   git clone https://github.com/bentay85/AI-Video-Call.git
   ```

   Choose the place before the downloads: the Python packages have to be set up
   again after a move.
4. Start Godot, choose **Import** and pick `project.godot` in the new
   `AI-Video-Call` folder. The first time, Godot takes a moment to import the
   avatars. There are no addons to download: godot-vrm and the MToon shader
   are in `addons/` and already switched on.
5. Press **F5** (Run Project).

Once Godot has imported the project, you can also start the app without the
editor. From the project folder, with your own path to Godot:

```powershell
& "C:\Godot\Godot_v4.7.2-stable_win64.exe" --path .
```

To get the newest code later, close the app and run `git pull` in the project
folder.

### 3. Download the models

<img src="docs/images/setup.png" width="760" alt="The Setup page with everything downloaded and loaded">

The app opens on its **Setup** page, which lists every dependency and model with
a light: red = not downloaded, yellow = downloaded but not the version this app
was tested with, green = ready.

1. Press **Download all**. It gets [uv](https://docs.astral.sh/uv/) (and with it
   Python and the backend's packages), llama.cpp, the speech-to-text runtime and
   all the models. A download that was stopped goes on where it was.
2. When everything is green the models load by themselves.
3. Press **Start Video Call**.

Everything goes into the app's own folder, except Python itself and the package
cache, which uv keeps in your user folder. The driver and CUDA have a light, too,
but their button only opens NVIDIA's website. Rest the mouse on an item to see
where it comes from and where it goes; its license is one click away. The list,
with pinned versions and checksums, is [`requirements.json`](requirements.json).

## Using the app

> [!TIP]
> **Wear headphones.** There is no echo cancellation, so the avatar could hear
> itself through your speakers.

### Before the call

- **Audio and video**: your name, muted or not, with or without your camera, and
  which camera, microphone and speakers to use. Your name and the camera are
  remembered; the rest is for this run only.
- **Avatar**: **Name** is what the avatar is called (John or Jane until you
  change it), **Gender** picks the male or female avatar, and **Voice** lists
  matching American and British voices. All stay for the whole call.

### In the call

- **Talk.** The microphone is on: just speak, and talk over the avatar to
  interrupt it. **Mute** closes the microphone.
- **Transcript** shows the conversation in writing and a text box, which works
  with the microphone open or not. Drag the panel's left edge to change its width.
- **Camera** and **Share screen** let the avatar see you or the whole monitor the
  app is on. To share one window only, choose it first under **Settings** >
  **General** > **Share**; it must not be minimised. With both on, the avatar
  sees the screen. While you share, the app is a small window that stays on top
  and is not in the pictures; **Stop sharing** brings the full window back.
- **Drop an image** on the window to attach it to your next message. It stays
  until the avatar has answered.
- **End call** goes back to the Setup page with the models still loaded. The next
  call is a new conversation.

### Settings

**Settings** has a page for each model, one to switch on logs and, in a call, one
for your name, microphone, speakers and what to share. Every setting is explained
in its tooltip and saved to `settings.json`.

The **system prompt** (under Qwen4) says who the avatar is; its name is added by
itself. Edit it and press **Update**; the next turn uses it.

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

## Development

[`DEVLOG.md`](DEVLOG.md) has the [design decisions](DEVLOG.md#design-decisions),
everything the app does and why, and [how to develop, test and build
it](DEVLOG.md#development). How AI agents work on the project is in
[`CLAUDE.md`](CLAUDE.md).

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
