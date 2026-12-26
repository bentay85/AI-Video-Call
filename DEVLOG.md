# DEVLOG.md

What AI Video Call does and why: its design decisions, its requirements and how
to develop it. How AI agents work on it is in [`CLAUDE.md`](CLAUDE.md); how to
install and use it is in the [`README.md`](README.md). This is not a changelog:
history lives in git.

Requirement ids (`R-n`) are stable, because code comments cite them. `B-n` ids in code comments are fixed bugs from an
earlier review.

## Objective
A Windows desktop app (Godot 4.7) showing a talking 3D avatar you hold a
real-time **voice conversation** with. The microphone is gated by Silero VAD;
Nemotron speech-to-text writes down what you say; Qwen4-35B-A3B, served by a
local llama.cpp server, answers and can see a desktop/webcam capture; Kokoro
TTS speaks the reply; the avatar lipsyncs it. It replicates the earlier
`ref/speech2speech_ai` app with VRM avatars and a Godot UI. Everything runs
locally on the user's GPU.

## Architecture
- **Godot client** (`scenes/`, `scripts/`): two pages, **Setup**
  (`setup.tscn`: files, loading the models) and then **Chat** (`chat.tscn`:
  avatar, lipsync, audio playback, settings), and supervision of the two
  services, which outlives the change of page.
- **Backend** (`backend/`, Python, uv): one WebSocket server on
  `ws://127.0.0.1:8765` that does TTS (Kokoro), VAD + microphone,
  speech-to-text (Nemotron), the LLM client, and desktop/webcam capture. Protocol docs: `server.py` / `voice.py`
  module docstrings.
- **llama-server** (`bin/llama.cpp/`, `models/Qwen4-35B-A3B/`) on
  `127.0.0.1:8080`.
- All model files live in `models/`, never in the Hugging Face cache (small
  ones bundled with a Python package may stay there).

### Memory budget (target: 16 GB VRAM, 32 GB RAM or more)
Measured on the RTX 4060 Ti 16 GB (16,380 MiB) with everything running:

| VRAM user | MiB |
|---|---|
| Windows desktop (varies) | 890 |
| Qwen4: weights 8,553, context 8192 + buffers 1,530, picture encoder | 10,330 |
| Kokoro (both voices warmed up) | 1,180 |
| Nemotron speech-to-text, CUDA runtime shared with Kokoro | 820 |
| Silero, CUDA runtime shared with Kokoro (added after the peak below was measured) | ~35 |
| Godot window (rest) | ~400 |
| **Peak: 1 MP picture + 3,000 words during a conversation** | **13,690** |

About 2.7 GB stay free. The Qwen4 engram takes 11 GB of RAM; llama-server
commits about 23 GB in all, so 32 GB of RAM is tight. If VRAM gets tight: `STT_DEVICE=cpu`
frees 0.8 GB and costs 0.15-0.7 s per spoken turn. Multi-token prediction
was measured (+490 MiB for 80 -> 88 tokens/s) and left off.

## Design decisions

The goal behind most of these is a natural conversation: people leave about
0.2 s between turns, and a pause of more than 2 s begins to feel wrong. The
app answers in about 0.8 s. Numbers here were measured on an RTX 4060 Ti 16 GB;
the exact behavior is under [Requirements](#requirements).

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

## Requirements

### Avatar and rendering
- [x] R-1 Godot 4.7 project (Forward+, d3d12) with the vendored godot-vrm and
      MToon addons.
- [x] R-2 Framing: one avatar, front view, head-and-shoulders, camera level
      with the eyes (a downward tilt clipped the crown). `avatar_framing.gd`
      derives the shot from the skeleton (HeadTop_End/Head down to Neck,
      `frame_fill` 0.90), keeps it inside the area the panels and the button
      bar leave visible, and pins the top of the body 24 px below the top
      of the window at any window height. A rig without head bones still gets a
      finite default shot. Soft two-light setup (top-left/top-right front)
      plus a sky ambient for MToon.
- [x] R-6 Lipsync: `viseme_driver.gd` samples the segment viseme spans at
      the audio playback position and drives blend shapes with
      attack/release smoothing. The mouth closes with the sound: the voice
      counts the pause after a sentence (up to 0.6 s) as part of its last
      sound, so the backend ends that span where nothing is heard any more,
      and the timings of a reply are dropped with its audio. Profile RPM15 (used) binds morphs named
      `viseme_aa` ... `viseme_nn` by name, several meshes per viseme (head +
      teeth). Profile VRM5 binds the standard VRM presets aa/ih/ou/ee/oh via
      godot-vrm's preset animations, so a plain VRM avatar can be added
      without Oculus morphs.
- [x] R-7 Idle life: `idle_driver.gd` adds randomized single/double blinks
      (VRM blink presets, or ARKit `eyeBlink*` morphs), breathing on the
      chest bone (shallower while speaking) and slow head look-around split
      between Neck and Head bones, applied as world-space rotations so any
      rig orientation works.
- [x] R-11 / R-13 Avatars: `assets/man_v2.vrm` and `assets/woman_v2.vrm`
      (vtubeme.com MetaPerson looks). Their 15 Oculus viseme morphs were
      renamed to `viseme_*` and registered as custom blend-shape groups
      (geometry unchanged), which gives far better lipsync than the five VRM
      vowel presets. The source files and the one-off conversion script are
      no longer kept.
- [x] R-16 Name, gender and voice, in this order, are picked in the section **Avatar** on the Setup
      page and are locked for the whole call: to change them the user ends the
      call and comes back to Setup. The settings in the call do not offer
      them. **Name** is what the avatar is called, John (male) or Jane
      (female) until changed. Each of the two keeps its own name (stored);
      an emptied field stands for the default. The name is not in the system
      prompt the user sees: the backend adds it (R-12).
      **Gender** (Male / Female) selects the
      3D avatar (`avatar_catalog.gd` `AVATARS`) and limits
      the voice list to that gender. The voice dropdown lists the backend's
      Kokoro catalog by accent and name ("American - Adam"), also before the
      models are loaded, but only the American and British voices: the
      others read the English replies by the spelling rules of their own
      language. Every entry is a voice: the one in use is selected, which is
      the stored pick or else the avatar's default (male am_adam, female
      af_heart). Each of the two keeps its own pick (stored), so changing the
      gender and back brings it back. A stored voice that is not in the list
      is replaced by the default. The phonemizer language follows the voice
      id's first letter (b=en-gb, e=es, f=fr-fr, h=hi, i=it, j=ja, p=pt-br,
      z=cmn, else en-us; these are espeak codes, and espeak has no "zh").
- [x] R-19 Arms at the sides: `arm_pose.gd` rotates the UpperArm bones from
      the rig's T-pose to ~7 deg off vertical when the call opens; the avatar
      faces the camera head-on.

### Speech (TTS) and streaming
- [x] R-3 Kokoro-82M via ONNX Runtime, CUDA with CPU fallback (the engine
      builds the session with an explicit provider order and degrades one
      provider at a time on init failure; `ONNX_PROVIDER` forces one). A
      run that lands on the CPU without being asked to says so in the log.
      **The fp32 export is required:** the fp16 one produces NaN audio for
      some inputs. A synthesis failure (non-finite audio included) is
      reported once per turn and never passes as silence. Model files:
      `models/kokoro/kokoro-v1.0.onnx` + `voices-v1.0.bin` (kokoro-onnx
      `model-files-v1.1` release; the only export with per-token durations).
      Kokoro is warmed up at startup.
- [x] R-4 Streaming playback: PCM16 mono 24 kHz chunks are sent as soon as
      each is synthesized and played gaplessly through an
      AudioStreamGenerator, so speech starts before the reply is complete.
      Speech goes first on the GPU: before each request the backend puts the
      `llama-server.exe` behind the LLM port (also an adopted one, never
      another program) in Windows' lowest GPU scheduling class
      (`gpu_priority.py`). Measured for a 4 s sentence while Qwen4 writes:
      1,050 -> 200 ms, for 5% fewer tokens/s (79 -> 75).
- [x] R-5 Phoneme timing: each segment header carries viseme spans in both
      id sets, `visemes` (VRM-5) and `oculus` (Oculus-15), so either profile
      can drive any avatar.
- [x] R-8 Queueing: new turns can start while the avatar speaks; segments
      play back-to-back without gaps or overlap.

### Conversation
- [x] R-12 Voice conversation: microphone (16 kHz, PortAudio) -> Silero VAD
      (`models/silero-vad/silero_vad.onnx` 6.3, MIT, fetched by the Setup
      page and run on ONNX Runtime, because the `silero-vad` package requires
      torch; on the graphics card like the other models, although the
      processor would do: the user wants only the Qwen4 engram in RAM. Measured
      per window of 32 ms: 0.5-0.7 ms, against 0.1-0.2 ms on the processor)
      -> speech-to-text (R-22) -> Qwen4
      gets the text -> streamed plain text -> every complete reply sentence
      goes to Kokoro as soon as it is confirmed -> audio + visemes
      to Godot.
      - Barge-in: speech detected while the assistant thinks or speaks
        cancels the turn, drops queued audio and aborts the LLM request at
        once, even during prefill before the first token.
      - Typing on the keyboard and other short noises change nothing: sound
        counts as speech after 0.19 s without a gap. (A key press fires the
        VAD for a window or two of 32 ms; "no", "hi" and "stop" last 8-17.)
      - System prompt = an editable persona, the facts of the call (R-29), the
        avatar's name (R-16; added by the backend, and it counts over any other
        name in the persona) and
        a fixed set of speech rules that is always appended: English unless the
        persona says otherwise (the small quant drifts into Chinese when not
        told), plain spoken sentences, a first sentence of <= 12 words for
        latency. Markdown and emoji that slip through are not spoken.
      - The default persona has no name in it: "You are a friendly and concise
        companion in a video call." The user
        edits it in a box of its own and presses **Update**, which is gray
        while the text is the one in use; the next turn uses the new prompt.
        Emptying the box brings the default back. Another avatar or name
        (R-16) leaves the text alone.
      - History: the last 6 turns, including interrupted turns (with what
        was already spoken). Words cut off before any reply are passed on
        with the next turn, so pausing in mid-sentence loses nothing.
        Pictures do not pile up: the model has only the latest one, and once
        its turn is answered just the note about it stays.
      - Sampling comes from the settings (R-32); the
        defaults are what Qwen and Unsloth recommend without thinking (0.7,
        0.8, top_k 20, min_p 0.01, presence penalty 1.5: tiny quants loop
        without it). The backend whitelists sampling keys and validates speed
        (0.5-2.0). The old Gemma-era defaults in a settings.json (0.0 / 1.0)
        are replaced on load, unless the file also has a top_k: then the
        user chose them.
      - Ready before the words are: while the user speaks or types, the
        backend has the LLM read the conversation so far (`llm.prime`,
        repeated every 0.6 s). Only the new words are left when the turn
        comes, and the GPU, which slows down after 1-2 idle seconds, is
        awake. Measured for spoken questions 5 s apart, from the detected
        end of speech: first token 345-460 -> 145-205 ms, first audio
        705-835 -> 405-530 ms.
      - The picture is read ahead, too (R-18): right after the conversation,
        then a new one every second while the user speaks. Each replaces the
        one before; the turn uses the latest and takes none of its own, or
        the model would have to read that first (0.3 s for a webcam, 0.8 s
        for a screen of 1 MP). No new one is started once the user pauses. A
        dropped image is read as soon as it is dropped. For this a picture is
        a message of its own (with its note in front, or the model
        overlooks some pictures), in front of the one with the words:
        llama-server can only go on from the start of the last message (the
        model has recurrent layers), so with both in one message it read the
        picture again.
      - The model is told what it sees: every message starts with a note, "the
        user, from their webcam", "the user's shared screen", "an image the
        user sent you" or "no picture: you cannot see the user or their
        screen now", also for the earlier messages. The transcript does not
        show these notes: pictures are sent all the time.
      - Transcript panel: "You:" lines for typed turns appear at submit
        time; spoken turns show "You: (...)" until speech-to-text is done
        (before the reply starts). A sound without words, a failed or an
        interrupted turn takes that line back.
        Model text is BBCode-escaped.
      - No echo cancellation: use headphones (speakers make the avatar
        interrupt itself).
      - R-31 The avatar's first sound comes within 2 s of the user's last
        word, the 0.2 s of silence that ends a turn included (the default; an
        older settings file with the earlier default of 0.5 s gets it, too).
        Longer pauses begin to feel unnatural (Miller 1968, cited in arXiv
        2507.22352);
        people leave about 0.2 s between turns. Tested on the real models:
        the average of three replies must stay under 1.2 s, so that a change
        that slows the app down shows before it is felt.
      - Per-turn latency: one `TIMING turn=N` line (every turn has its own
        N) with stage deltas from end of speech to audible playback (Godot
        reports its receive/play times back in `voice_timing`).
- [x] R-22 Speech-to-text: NVIDIA **Nemotron Speech Streaming EN 0.6B**
      (`models/nemotron-stt/`, q8_0 GGUF from NVIDIA's own repository), run
      inside the backend by NVIDIA's NeMo-Speech.cpp 0.4.0 (`bin/nemo-speech/`,
      called through its C API with ctypes: no extra Python package, port or
      process). Needed because Qwen4 takes no audio. English only, writes
      punctuation and capitals, NVIDIA Open Model License. Measured on the
      GPU: 12 / 18 / 38 ms for 2 / 5 / 11 s of speech, so the utterance is
      transcribed in one go at end of speech although the model could stream.
      Falls back to the CPU with a warning. Graphics card or processor, and
      punctuation on or off, are settings (R-32); `STT_DEVICE` wins over the
      setting.
      Sound without words (cough, door) is not answered. If it cannot load,
      typed turns still work and the mute button says why.
- [x] R-18 Conversation box and vision:
      - Typed text is a conversation turn (the avatar speaks the model's
        reply, never the typed text), with or without the microphone open.
      - The microphone is on when the Chat page opens, so the user can just
        talk, unless they joined muted (R-28). **Mute / Unmute** (microphone icon, crossed out and red
        while muted) closes and opens the device; a reply under way goes on.
        If the microphone cannot be opened the button becomes **Retry mic**
        with the reason in its tooltip; a newly connected one is tried by
        itself. Headless tests never open it.
      - The avatar sees the screen (Share screen) or the webcam (Camera) as a
        picture taken while the user speaks, one every second, of which the
        latest counts (R-12); at the end of speech when there is none yet
        (both on: R-26). The screen is the whole monitor (R-27), named in absolute
        virtual-desktop pixels (negative for monitors left of/above the
        primary), grabbed region-only via `mss`, DPI-aware. The webcam handle stays open between turns
        (opening costs ~1 s). Capture failure is a warning, not a failed
        turn. A typed message carries a webcam picture taken while typing, or when
        it is sent if that is over 3 s ago;
        never the screen, since there is no text box while it is shared.
      - An image dropped on the window (png/jpg/webp/bmp/gif, <= 2 MB)
        replaces the automatic capture until a message (typed or spoken) that
        carries it is answered: until the first sound of the reply. A user
        who pauses and goes on, a sound without words or a failed reply does
        not use it up, and its tile and Remove button stay until then. No
        pictures of the camera or the
        screen are taken for the model until then. Remove takes it back before
        that; the model may have read it ahead (R-12), but no reply uses it.
- [x] R-21 (c) The model gets at most 0.5 megapixels per image (desktop,
      webcam and dropped images are downscaled by one helper). The size can be
      changed from 0.1 to 2 (R-32): more shows smaller text, but takes longer
      to read.

### UI
- [x] R-25 Look: one shared dark theme (`ui/app_theme.gd`: colors, Segoe UI,
      buttons, fields, cards, tooltips) for both pages. One bright button per
      page marks the next step. Resizing: Setup
      has two columns, centered and at most 1160 px wide together: on the left
      Dependencies, Models and Credits, on the right the user's audio and
      video (R-28) and the avatar (R-16). In a window narrower than about
      1110 px they are stacked, the right one on top. The columns scroll
      when the window is low, with the buttons below always in view; a size or
      place the user gave the window on Setup is kept when Chat opens.
- [x] R-20 Layout: a video call. The avatar fills the window; a bar at the
      bottom has round buttons with an icon and a name: **Mute**,
      **Camera**, **Share screen**, **Transcript**, **Settings**. The first
      three are blue while they work and red while they do not (also Mute and
      Camera on Setup); the last two are blue while their panel is open, else
      gray. **End call**, a wider red one, goes back to the Setup page: the
      models stay loaded, and microphone, camera and name stay as they were.
      The next call is a new conversation.
      - Transcript opens the conversation and the text box on the right. The
        user drags its left edge to make it wider or narrower: 280 px until
        then, 240 to 900 px, never more than 60% of the window; the width is
        stored. Settings opens the settings (R-32), a box in the middle of
        the window, over everything else. The call starts with
        the transcript open and the settings closed. Dropping an
        image opens the transcript.
      - A typed message is sent with the button beside the text box (an
        arrow); Enter does the same. The text box has no tooltip.
      - The avatar moves to the middle of what the transcript leaves free.
        Nothing overlaps its face, another control or its own text, except
        the settings while they are open.
      - There is no status display: Setup made sure that everything is
        loaded. A service that stops, or a lost link, is said once in the
        transcript. While that is closed, such a line stands over the bar for
        8 s; a warning (e.g. no webcam picture) until the user is heard.
      - Settings rows show a name only; the explanation is in the tooltip.
        Panels never overflow their backgrounds at any window size: a page of
        the settings scrolls when the window is too low, and a long image name is
        shortened (full path in its tooltip).
- [x] R-21 (d) Window: titled **AI Video Call** (without Godot's "(DEBUG)")
      and maximised at the start; it resizes freely (min 760x600). Stretch is
      disabled so fonts (13 px) and panels keep their physical size and only
      the avatar and the picture tile absorb resizes.
- [x] R-26 Camera and Share screen are independent of each other. Both are off
      when a call starts, unless the camera was switched on on the Setup page
      (R-28), and never stored, so nothing is shown by surprise.
      With both on the model gets the screen only: two pictures would slow
      every reply down. The camera is closed, light included, as soon as it
      is switched off. Start Video Call and End call keep it open and its
      picture on: the backend waits 5 s for the next page before closing it.
- [x] R-27 Share screen shares what is chosen under **Share** in the call's
      settings (page General): the **whole screen** (the default), which is
      the whole monitor the app is on when it is pressed, or **one window**
      out of a list of all open ones, kept up to date while the settings are
      open and without the app's own. The button then reads **Share window**.
      The choice holds for this run and is not stored. Only that window is in
      the picture, also when others lie over it (`shared_window.py`,
      PrintWindow; no extra package). A minimised or closed window, or one that gives no
      picture (some full screen games, protected videos), means a warning and
      an answer without a picture, **never** the whole screen instead.
      Either way sharing turns the app into a small window (340x420, resizable, in
      the bottom right corner of that monitor, always on top) with the avatar,
      **Mute** and **Stop sharing**. Stop brings back the window as it was,
      with its panels. The small window is left out of the pictures
      (`exclude_from_capture`): they show what is behind it. Nothing else is in it: no user's tile (the
      camera stays on if it was) and no panel.
- [x] R-29 The user has a name, "User" until changed under "Your name" on the
      Setup page or in the settings (stored). Every system prompt, also one
      the user wrote, for both avatars, goes on with: this is a live video call
      with them by name, who can switch the webcam and screen sharing on and off, and
      the avatar sees only what is on. It says the name only when that is
      natural, such as in a greeting, not in every reply. Their tile shows their initials while the camera is off.
- [x] R-21 (e) Live tiles, 16:9, in the bottom right corner of the call: the
      user's camera (mirrored, as in any video call), a third of the free
      width up to 560 px and always there, and above it, smaller, an image
      the user dropped, until it is answered (R-18). The backend streams
      the camera as JPEG at 30 fps, dropping frames rather than queueing when the
      link lags; the whole picture is visible, undistorted (late frames after
      switching off are discarded). Nothing shows that the model gets a
      picture: it does so every second while the user speaks (R-12).

### Settings
- [x] R-32 The settings are a box in the middle of the window, on both pages:
      a **Settings** button at the top of Setup and one in the call's bar open
      and close it, as do its cross and Esc. A sidebar picks a model, the rest
      shows what can be changed about it, and **Reset to defaults** puts that
      model's rows back (not the system prompt):
      - **Qwen4**: system prompt, temperature, top_p, top_k, min_p, repeat
        penalty, presence penalty, max tokens, picture size (R-21).
      - **Nemotron**: graphics card or processor, punctuation and capitals.
        Counts at once; another device loads the model again beside the
        running one (a few seconds), and a failure is a warning.
      - **Kokoro**: speaking speed (0.5-2.0). Its voice stays on Setup (R-16).
      - **Silero**: speech threshold, shortest speech, the pause that ends a
        turn, longest turn.
      A last page, **Logs**, has the switch for writing logs (R-9).
      In the call a first page, **General**, has the user's name, microphone
      and speakers, which on Setup are on the page itself.
      Not offered because they were found to change nothing here: Nemotron's
      word boosting (this model file has no tokenizer for it), Kokoro's pause
      options (replies are spoken sentence by sentence), Silero's speech pad
      (the tracker keeps its own 0.26 s before the first word).
- [x] R-21 (a/b) + R-12 Settings file `settings.json` (repo root in editor
      runs, `user://` in exported builds; gitignored). Stored: avatar,
      the avatars' names, the user's name,
      their voices ("" = the default), system prompt, the models' values (R-32: `sampling`,
      `stt`, `tts`, `vad`), the transcript's width, whether logs are written (R-9), vision
      (camera). A missing file is created with
      the defaults; a corrupt one falls back to them; unknown keys are
      dropped on the next save; numbers are clamped to the UI ranges on
      load. Saves are atomic (temp file + rename) and debounced (0.4 s,
      flushed on exit).
      Edits reach the running conversation from the next turn on (VAD values
      also while the mic is open).
      **Audio devices are never stored**: every run starts on the system
      default mic and speakers, and the pickers hold a this-run choice only
      (shared by the Setup and the Chat page), because a stored device name goes stale when a headset reconnects or
      switches Bluetooth profile and then silently means silence.
      Headless (test) runs that do not name a scratch file keep settings in
      memory and never touch the user's file.
- [x] R-12 Audio devices: the mic list comes from the backend (one entry per
      physical device across host APIs, without Windows' two aliases for the
      default one, driver-path Bluetooth names folded
      to "Headset (X)"); the speaker list is re-queried every second so a
      late headset appears. A microphone that is connected, removed or made
      the Windows default while the app runs shows up in the list within
      about 2 s, and an open microphone moves along (PortAudio only sees new
      devices after a restart, so the backend asks Windows every second and
      restarts it on a change). Picking another microphone applies at once.
      **WDM-KS input devices are never listed or
      opened**: opening a Bluetooth hands-free mic through WDM-KS drops the
      same headset's stereo output for every app. A silent microphone raises
      no warning (the user is often just quiet). A mic and speaker that
      share one Bluetooth device show a one-line warning.

### Services and robustness
- [x] R-23 Setup page (`setup.gd`, the first page), step 1: everything the
      app needs is on this PC. Two sections, **Dependencies** (driver, CUDA,
      uv, Python packages, llama.cpp, speech-to-text runtime) and **Models**.
      - What the colors mean stands above the Dependencies box, on the right.
      - Traffic lights: **red** = not downloaded, incomplete or no longer in
        its place, **yellow** =
        downloaded but not the latest, **green** = ready for use. "Latest"
        means the version this app was tested with, pinned in
        `requirements.json`, not the newest one online: that works
        offline and an untested release cannot break the app. The NVIDIA
        driver is green when it is the tested version **or newer**. Yellow
        does not block the next step.
      - A row is one line: light, name, size, **license link**, state, button.
        Resting the mouse on it opens a card with what the item is for, the
        exact address(es) it is downloaded from and the full path it goes to
        on this PC, always inside the project folder or, for an exported
        build, the folder of the exe.
      - Licenses can be read before downloading. An item with several parts
        (llama.cpp with the CUDA runtime, every Python package) opens a list.
        They are kept in `requirements.json`.
      - Red rows have a **Download** button, yellow ones **Update**; **Download
        all** takes every red and yellow item. Items queue up and one failure
        does not hold back the rest. A progress bar per item and one for
        everything show percent, size, speed and the time left at the current
        speed. Stop keeps what arrived and the next download resumes there.
      - `requirements.json` is the one list of requirements; versions,
        sizes and SHA-256 are pinned. A file gets its real name only after its
        size and SHA-256 match; an archive is unpacked beside the old version
        and swapped in. At startup only presence, size, build and Python
        package versions (against `uv.lock`) are checked: hashing 23 GB each
        time would take minutes.
      - The exe can be put in any folder before Setup. The app need not work
        after its files are moved, but Setup must show it: what is gone from
        its place is red. Moving the whole folder turns the Python packages
        red ("Folder was moved"), because they hold the full path they were
        set up in; downloading them again repairs that.
      - The driver and CUDA/cuDNN need NVIDIA's own installers, so their
        button opens the website. CUDA/cuDNN is optional: without it Kokoro
        runs on the CPU.
      - There is no button to look at the disk again: the page does so by
        itself when the user comes back to its window.
      - Transfers use Windows' own `curl.exe` and `tar.exe` (Godot's HTTP
        client cannot resume).
- [x] R-30 Credits at the end of the list on the Setup page, for what is part
      of the app itself: the avatars, Godot, godot-vrm and the MToon shader,
      each with links to its maker and its license. The rows look like those
      above: the word **License** is in line with theirs, the license's name
      is in its tooltip, and the maker's name stands to its left. The avatars
      ("Nova" and "Ember", without the names they have in the app) are CC BY
      4.0: credit to VTubeMe, and, in a tooltip on the row, how they were
      modified (R-11).
- [x] R-24 Setup page, steps 2 and 3. As soon as nothing required is red, every
      model is loaded into VRAM without a click (in RAM by design: the Qwen4
      engram and its small input table),
      at the start as after a download. A progress bar and a line show what
      is still loading, then the VRAM in use. A failure is explained and not
      repeated by itself: the Start button then reads **Try again** and does
      so. An update of
      something in use stops the services and loads everything again when it
      is done. **Start
      Video Call** lights up only when everything is loaded and opens the
      Chat page. The services belong to neither page, so nothing is loaded
      twice; closing the app on either page stops them.
      The backend itself starts with the page (`--wait`: it holds no model
      until asked), and stops while its Python packages are replaced.
      **Where each model runs** stands in its row once everything is loaded,
      as found out and not as asked for: graphics card, processor or memory
      (RAM). The Qwen4 engram in memory is green like a model on the graphics
      card, because it belongs there.
      For Qwen4 with its picture encoder that is judged by the
      graphics memory Windows counts for llama-server: less than its weights
      need means that a part is not there. A model that should be on the
      graphics card but is not, or a speech-to-text or Silero that did not load, is
      marked yellow or red, with the reason in the row's card, and named in
      the line at the bottom instead of "Everything is loaded". The call can
      still start. Nemotron on the processor by choice (R-32) is no warning;
      a change of that setting shows in the row. If the memory cannot be
      read, the Qwen4 rows make no claim.
- [x] R-28 Setup page, "how to join", as in Zoom: round **Mute** and **Camera**
      buttons, the camera (**Video input**), microphone and speakers to use, the user's name and own picture.
      All of it works as soon as the page is open, before any model is
      loaded (R-24): the picture appears when the camera is switched on, and
      every camera and microphone is listed by name, also one that is
      connected later. Another camera is shown at once. The call starts
      exactly so. The choices hold for this run only, except the name, which
      camera (`vision.camera`) and the avatar: the next start is
      unmuted, without the camera, on the system's default audio devices. If
      the chosen camera is not connected, another one is used. The
      microphone itself is not opened before the call.
- [x] R-14 llama.cpp: pinned build b13368 (release v1.2.0, Windows CUDA 13.5)
      plus its cudart DLLs in gitignored `bin/llama.cpp/`, installed by the
      Setup page.
- [x] R-15 Process supervision (`process_supervisor.gd`): the app starts
      llama-server (Qwen4-35B-A3B UD-IQ1_S + BF16 picture mmproj, reasoning
      off; all 42 layers on the GPU, the 11 GB engram in real RAM, which
      needs `--load-mode none`; ~75 tokens/s while speech goes first, R-4) and the backend, and stops exactly what it started on
      exit (tree kill) so VRAM is released. A service already serving its
      port is adopted, never double-started or killed. Pid files in `logs/run/`
      let the next start reap processes of a crashed run (only if the image
      path matches and no other window of the app is using them). Ready = port open and, for llama-server, `/health`
      returning 200; a periodic watch reports a service that
      dies later (llama-server: `/health`; the backend: its process). Probes run
      off the main thread so the window never freezes.
- [x] Security (backend): listens on loopback only; refuses WebSocket
      handshakes that carry a browser `Origin` (any web page could otherwise
      drive the microphone and screen capture); honours a client `llm_url`
      only if it is a loopback host.
- [x] Security (llama-server): any web page in the user's browser could reach
      its port. It therefore answers only with an API key, which the app makes
      up anew at every start (256 random bits), hands to llama-server and the
      backend in the environment (`LLAMA_API_KEY`; not on the command line,
      never in a log or file), and its own web page is switched off
      (`--no-ui`). Only `/health` needs no key. A key already set in the
      environment is used instead: that is how a llama-server started by
      hand can be shared. One with an unknown key gives an error that says so.
- [x] Backend responsiveness: blocking work (device enumeration, session
      start/stop, image decode, synthesis) runs off the asyncio loop, so
      frames and pings keep flowing.
- [x] R-9 Logging: **off unless the user switches on Write logs** in the
      settings (page Logs, on both pages; `logs.enabled`), so whoever gets the
      exe has no logs, which contain what was said, without asking for them.
      Off means that neither the app, the backend nor llama-server writes a
      file, and that the app's start still deletes the logs of earlier runs.
      Godot's own `user://logs` is off for good. The setting is read once, at
      the start of the app, so that all logs of a run belong together.
      Messages that point to the logs say how to switch them on while they
      are off. Headless (test) runs and a backend started by hand always log.
      When on, both sides write `logs/<tag>-YYYYMMDD-HHMMSS.log` per run
      (gitignored; key steps, parameters, timings, full errors with backtraces).
      **Starting the app deletes the logs of earlier runs**, those of tests
      too, so that whoever debugs finds only the current run; `logs/run/`,
      `logs/test/` and what another program still writes to stay. Going from
      page to page is no start. Tests delete nothing: they keep the 20 newest
      per tag (test-run summaries too). Logs stay small: no per-frame lines, a repeated
      message/error is sampled with a suppression count, files stop at
      20 MB. Test runs log as `test-godot` / `test-tts`. Godot's engine
      errors are captured via the `Logger` API. Diagnostics: one audio-state
      line at startup, generator underruns (the buffer ran empty while more
      speech was due, not merely low) logged once per stall. Libraries'
      debug lines stay out, Pillow's about every opened picture included.
- [x] R-17 Hassle-free deployment: ship one exe (64-bit Windows) with the
      avatars, the backend source and `requirements.json` inside. It
      unpacks what Python must run next to itself, again after an update, and
      Setup (R-23) downloads everything else there.
      The models are not inside: they are 22 GB, and Windows starts no exe
      over 4 GB. Settings, logs, tests and the
      author's name and address are not inside either. In the
      project's own folder the exe unpacks nothing, so that it does not
      replace the source; where it cannot write, Setup says so.
      The export is `export_presets.cfg`, the exe `build/AI Video Call.exe`.
      The dev workflow stays unchanged.
      Runtime target: >= 16 GB VRAM, >= 32 GB RAM, model weights on the GPU.

## Development

How the project is worked on, also by AI agents, is in [`CLAUDE.md`](CLAUDE.md).

### Project layout

| Path | What it is |
|---|---|
| `scenes/`, `scripts/` | Godot client: UI, avatar framing, lipsync and idle motion, audio playback, settings, process supervisor. |
| `assets/` | The two avatars (`man_v2.vrm`, `woman_v2.vrm`); the app icon and button icons in `icons/`. |
| `addons/` | Vendored [godot-vrm](https://github.com/V-Sekai/godot-vrm) and MToon shader. |
| `backend/` | Python backend (uv project): text-to-speech, microphone and VAD, speech-to-text, LLM client, screen and webcam capture, one WebSocket server. |
| `tests/` | `run_tests.ps1` runs everything; Godot tests in `godot/`, Python tests in `backend/`. |
| `docs/` | Pictures for the README. |
| `requirements.json` | What the Setup page checks and downloads. |
| `models/`, `bin/` | Model weights; llama.cpp and speech-to-text binaries (not in Git). |
| `logs/`, `settings.json` | Logs, with the pid files in `logs/run/`, and user settings (not in Git). |

### Services

The app starts the backend and llama-server and stops both when it closes, which
frees the graphics memory. A service you already started is adopted instead of
started twice. llama-server is protected with a new random key at every start;
to share one that you start yourself, set the same `LLAMA_API_KEY` in the
environment of both.

To run the backend alone, for debugging (`ws://127.0.0.1:8765`):

```powershell
uv run --project backend backend
```

And in a second window:

```powershell
uv run --project backend python tests/backend/speak_client.py "Hello"
```

| Environment variable | Meaning |
|---|---|
| `TTS_MODEL`, `TTS_VOICES` | model paths |
| `TTS_HOST`, `TTS_PORT` | address, `127.0.0.1` and `8765` by default; keep it loopback |
| `ONNX_PROVIDER` | force one, for example `CPUExecutionProvider` |
| `STT_DEVICE` | `cpu` moves speech-to-text off the GPU |
| `TALKAVATAR_LOGS` | `0` = no log file; the app sets it from its settings |
| `TALKAVATAR_NO_SPAWN` | `1` stops the app from starting the services |

### Tests

```powershell
powershell -ExecutionPolicy Bypass -File tests/run_tests.ps1
```

This runs the backend tests (with the real models on the GPU), every headless
Godot test, the live backend and llama-server tests, and the whole app holding a
conversation: one PASS/FAIL line each, with the full output in `logs/test/`. The
last line says whether it was the full suite. `-NoLive` skips the live tests,
`-NoWindow` the one that opens the app briefly, `-Only <name>` runs a subset and
`-List` shows what would run. Live tests are skipped while the app is running,
because they need ports 8765 and 8080.

Not covered by any test, so checked by hand: a real microphone, speakers and
webcam, display scaling other than the test PC's, moving between monitors, the
full download of the models, and the exported exe.

### Building the exe

In Godot, install the export templates once (**Editor** > **Manage Export
Templates**, version 4.7.2), then from the project folder, with your own path to
Godot:

```powershell
New-Item -ItemType Directory -Force build; & "C:\Godot\Godot_v4.7.2-stable_win64_console.exe" --headless --path . --export-release Windows
```

This writes `build/AI Video Call.exe`, one file of about 160 MB with the avatars,
the backend's source and the list of requirements inside. The models are not,
because Windows starts no exe over 4 GB. At its first start it unpacks the backend
beside itself, and its Setup page downloads the rest there.
