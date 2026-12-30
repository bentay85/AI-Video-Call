extends RefCounted
## Advanced mode (R-38): versions newer than the tested ones, and other
## language models. Static only.
##
## A newer version lies beside the tested one and never replaces it:
##   bin/llama.cpp-newest/   llama.cpp, unpacked by installer.gd
##   backend/newest/         the backend's packages in an environment of their
##                           own, with the pyproject.toml and uv.lock it is of
## Each has a build.txt, written last: without it, it is not there.

const Log := preload("res://scripts/log.gd")
const Requirements := preload("res://scripts/setup/requirements.gd")

const LLAMA := "newest-llama"
const PYTHON := "newest-python"
const DIRS := {LLAMA: "bin/llama.cpp-newest", PYTHON: "backend/newest"}
const NAMES := {LLAMA: "llama.cpp", PYTHON: "Python packages"}
const PACKAGES := "backend/newest/.venv/Lib/site-packages"
const LLAMA_RELEASES := \
	"https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=30"
const STT_RELEASE := \
	"https://api.github.com/repos/handy-computer/transcribe.cpp/releases/latest"
## Each of these is held to a version by something that is not a package:
## CUDA 12, and the build of transcribe.cpp for it (see relax()).
const HELD := ["onnxruntime-gpu", "transcribe-cpp", "transcribe-cpp-native-cu12"]

const MODELS := "models"
## Weights and picture encoder that fit beside the other models: those peak at
## 15,100 MiB together with the 10,754 MiB of the tested ones.
const OTHERS_MIB := 4340
## Sizes of the fixed-size values in a GGUF header, by type.
const GGUF_SIZES := {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8,
	11: 8, 12: 8}
const GGUF_STRING := 8
const GGUF_ARRAY := 9


## For the installer.
static func item(id: String) -> Dictionary:
	return {"id": id, "name": NAMES[id], "kind": id, "dest": DIRS[id],
		"urls": [LLAMA_RELEASES if id == LLAMA else "https://pypi.org"]}


## What is there: "b13802-cuda12.4" or a date; "" = nothing that can be used.
static func build(id: String, root: String) -> String:
	var lines := FileAccess.get_file_as_string("%s%s/%s" % [root, DIRS[id],
		Requirements.MARKER]).split("\n")
	if id == PYTHON and lines[0] != "" and (lines.size() < 2
			or lines[1] != lock_id(root)
			or Requirements.moved(root + "backend", root + PACKAGES)):
		return ""   # made for another version of the app, or another folder
	return lines[0].strip_edges()


## The tested packages that a newer set was made from.
static func lock_id(root: String) -> String:
	return FileAccess.get_md5(root + "backend/uv.lock")


# ------------------------------------------------------------------ llama.cpp

## The newest build for CUDA 12 in GitHub's list, as an item of the kind
## "archive"; {} when there is none. Not every release has all the files.
static func pick_llama(releases: Variant) -> Dictionary:
	var re := RegEx.create_from_string(
		"^llama-(b\\d+)-bin-win-cuda-(12\\.\\d+)-x64\\.zip$")
	for release: Variant in releases if releases is Array else []:
		for asset: Variant in release.get("assets", []) \
				if release is Dictionary else []:
			var m := re.search(String(asset.get("name", "")))
			var digest := String(asset.get("digest", ""))
			if m == null or not digest.begins_with("sha256:"):
				continue
			var out := item(LLAMA)
			out.merge({"kind": "archive", "strip": 0,
				"build": "%s-cuda%s" % [m.get_string(1), m.get_string(2)],
				"needs": ["llama-server.exe", "ggml-cuda.dll"],
				"parts": [{"size": int(asset["size"]),
					"sha256": digest.trim_prefix("sha256:"),
					"url": String(asset["browser_download_url"])}]}, true)
			return out
	return {}


# ------------------------------------------------------------ Python packages

## pyproject.toml with room for newer packages: "==1.2" becomes ">=1.2", but
## for HELD. transcribe.cpp moves with its CUDA 12 build, when `stt` (GitHub's
## latest release) has one.
static func relax(toml: String, stt: Variant = null) -> String:
	var out := toml.replace("\r", "")
	for m in RegEx.create_from_string(
			"(?m)^    \"([\\w-]+)(\\[[^\\]]*\\])?==([^\"]+)\"").search_all(out):
		if not HELD.has(m.get_string(1)):
			out = out.replace(m.get_string(), "    \"%s%s>=%s\"" % [
				m.get_string(1), m.get_string(2), m.get_string(3)])
	var re := RegEx.create_from_string("^transcribe_cpp_native_cu12-"
		+ "(\\d+(?:\\.\\d+)+)-py3-none-win_amd64\\.whl$")
	for asset: Variant in stt.get("assets", []) if stt is Dictionary else []:
		var m := re.search(String(asset.get("name", "")))
		if m == null:
			continue
		out = RegEx.create_from_string("(\"transcribe-cpp(?:-native-cu12)?==)"
			+ "[^\"]+").sub(out, "${1}" + m.get_string(1), true)
		out = RegEx.create_from_string(
			"(transcribe-cpp-native-cu12 = \\{ url = \")[^\"]+").sub(out,
			"${1}" + String(asset["browser_download_url"]))
	return out


## What an update brought, from both lock files: "numpy 2.5.5 -> 2.6.0".
static func changes(root: String) -> PackedStringArray:
	var old := _locked(root + "backend/uv.lock")
	var now := _locked(root + DIRS[PYTHON] + "/uv.lock")
	var out := PackedStringArray()
	for name: String in now:
		if old.get(name, "") != now[name]:
			out.append("%s %s -> %s" % [name, old.get(name, "none"), now[name]])
	return out


static func _locked(path: String) -> Dictionary:
	var out := {}
	for m in RegEx.create_from_string(
			"(?m)^name = \"([^\"]+)\"\\nversion = \"([^\"]+)\"").search_all(
			FileAccess.get_file_as_string(path).replace("\r", "")):
		out[m.get_string(1)] = m.get_string(2)
	return out


# ------------------------------------------------------------ language models

## The language models in models/, one folder each: {"path" (relative to the
## root), "name", "mmproj" ("" = none, it cannot see), "mib" on the card}.
static func models(root: String) -> Array[Dictionary]:
	var out: Array[Dictionary] = []
	var dirs := DirAccess.get_directories_at(root + MODELS)
	dirs.sort()
	for folder in dirs:
		var dir := "%s/%s/" % [MODELS, folder]
		var files := Array(DirAccess.get_files_at(root + dir)).filter(
			func(f: String) -> bool: return f.to_lower().ends_with(".gguf"))
		files.sort()
		var mmproj := ""
		var found: Array[Dictionary] = []
		for file: String in files:
			var part := RegEx.create_from_string(
				"-(\\d{5})-of-\\d{5}\\.gguf$").search(file)
			if part != null and part.get_string(1) != "00001":
				continue
			var head := read_gguf(root + dir + file)
			var arch := String(head.get("general.architecture", ""))
			if arch == "clip":
				if mmproj == "" and head.get("clip.has_vision_encoder", false):
					mmproj = dir + file
			elif head.has(arch + ".context_length"):
				var bytes := 0
				for other: String in files:
					if other == file or part != null and other.begins_with(
							file.left(part.get_start())) \
							and _tensors(root + dir + other) != 1:
						bytes += Requirements.file_size(root + dir + other)
				found.append({"path": dir + file, "name": file.get_basename() \
					if part == null else file.left(part.get_start()),
					"mib": bytes >> 20})
		for model in found:
			model["mmproj"] = mmproj
			if mmproj != "":
				model["mib"] += Requirements.file_size(root + mmproj) >> 20
			out.append(model)
	return out


## A part with a single tensor is the memory table of Qwen4 (engram), which
## stays in RAM.
static func _tensors(path: String) -> int:
	var f := FileAccess.open(path, FileAccess.READ)
	if f == null:
		return 0
	f.seek(8)
	return f.get_64()


## The header of a GGUF file up to its tokenizer, which is long; {} when it is
## none. Lists are left out.
static func read_gguf(path: String) -> Dictionary:
	var out := {}
	var f := FileAccess.open(path, FileAccess.READ)
	if f == null or f.get_buffer(4).get_string_from_ascii() != "GGUF":
		return out
	f.get_32()   # version
	f.get_64()   # tensors
	for i in mini(f.get_64(), 1000):
		var key := _gguf_string(f)
		if key == "" or key.begins_with("tokenizer.") or f.eof_reached():
			break
		var type := f.get_32()
		if type == GGUF_STRING:
			out[key] = _gguf_string(f)
		elif type == GGUF_ARRAY:
			var of := f.get_32()
			var count := f.get_64()
			if of == GGUF_STRING and count < 1000:
				for n in count:
					_gguf_string(f)
			elif GGUF_SIZES.has(of):
				f.seek(f.get_position() + count * GGUF_SIZES[of])
			else:
				break
		elif GGUF_SIZES.has(type):
			var bytes := f.get_buffer(GGUF_SIZES[type])
			bytes.resize(8)
			out[key] = bytes[0] != 0 if type == 7 else bytes.decode_s64(0)
		else:
			break
	return out


static func _gguf_string(f: FileAccess) -> String:
	var size := f.get_64()
	if size < 0 or size > 1 << 20:
		return ""
	return f.get_buffer(size).get_string_from_utf8()


## What the settings (`advanced`) come to on this PC: {"llama", "python": the
## build, "model", "mmproj": the files}, each "" for the tested one. What is
## not there any more counts as not chosen.
static func choice(advanced: Dictionary, root: String) -> Dictionary:
	var out := {"llama": "", "python": "", "model": "", "mmproj": ""}
	if not advanced["enabled"]:
		return out
	if advanced["llama"]:
		out["llama"] = build(LLAMA, root)
	if advanced["python"]:
		out["python"] = build(PYTHON, root)
	if advanced["model"] != "":
		for model in models(root):
			if model["path"] == advanced["model"] and model["mmproj"] != "":
				out["model"] = model["path"]
				out["mmproj"] = model["mmproj"]
	return out
