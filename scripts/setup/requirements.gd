extends RefCounted
## What the app needs on disk (R-23), read from requirements.json, and
## whether it is there. Static only; downloading lives in installer.gd.
##
## Item kinds:
##   file     one model file, complete when its size matches
##   archive  zip(s) unpacked into `dest`, complete when build.txt (written
##            last) names the pinned build and the `needs` files exist
##   python   the backend's environment, built by `uv sync`; its packages are
##            compared with uv.lock
##   system   DLLs of a driver or toolkit that only the user can install; with
##            `tested_version`, the graphics driver must be that or newer
##
## The hash of a file is checked once, when it is downloaded: hashing 23 GB
## on every start would take minutes.

const Log := preload("res://scripts/log.gd")

const MANIFEST := "requirements.json"
const MARKER := "build.txt"
## Here, but not the version the app was tested with: the yellow light.
const MISSING := "missing"
const OUTDATED := "not the latest"
## Python remembers the full path of the folder it was set up in and does not
## start from another one; downloading it again repairs it.
const MOVED := "set up in another folder"

static var _driver := ""   # asked once; forget() asks again


## The manifest's items; empty (and an error) when it cannot be read.
static func load_items(path: String) -> Array[Dictionary]:
	var out: Array[Dictionary] = []
	var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(path))
	if not (parsed is Dictionary) or not (parsed.get("items") is Array):
		push_error("Setup: cannot read %s" % path)
		return out
	out.assign(parsed["items"])
	return out


## "" when `item` is complete, else what is wrong with it, for the user.
static func problem(item: Dictionary, root: String) -> String:
	match String(item["kind"]):
		"file":
			var path := root + String(item["path"])
			if not FileAccess.file_exists(path):
				return MISSING
			if file_size(path) != int(item["size"]):
				return OUTDATED
		"archive":
			var dest := root + String(item["dest"]) + "/"
			if not FileAccess.file_exists(dest + MARKER):
				return MISSING
			if FileAccess.get_file_as_string(dest + MARKER).strip_edges() \
					!= String(item["build"]):
				return OUTDATED
			for need in item["needs"]:
				if not FileAccess.file_exists(dest + String(need)):
					return "incomplete"
		"python":
			if not FileAccess.file_exists(root + String(item["path"])):
				return MISSING
			if moved(root + String(item["lock"]).get_base_dir(),
					root + String(item["packages"])):
				return MOVED
			if not _packages_match(root + String(item["lock"]),
					root + String(item["packages"])):
				return OUTDATED
		"newest-llama", "newest-python":   # newest.gd
			if not FileAccess.file_exists(
					root + String(item["dest"]) + "/" + MARKER):
				return MISSING
		"system":
			for dll in item["dlls"]:
				if find_on_path(dll) == "":
					return "missing (%s)" % dll
			if item.has("tested_version") and not version_at_least(
					driver_version(), String(item["tested_version"])):
				return OUTDATED
	return ""


## The installed NVIDIA driver, like "621.24"; "" when it does not say.
static func driver_version() -> String:
	if _driver == "":
		_driver = nvidia_smi("driver_version")[0]
		Log.log("Setup: NVIDIA driver \"%s\"" % _driver)
	return _driver


static func forget() -> void:
	_driver = ""


## Numbers part by part: 1000.5 is newer than 621.24, 621.5 is older.
static func version_at_least(have: String, want: String) -> bool:
	if have == "":
		return false
	var a := have.split(".")
	var b := want.split(".")
	for i in maxi(a.size(), b.size()):
		var x := int(a[i]) if i < a.size() else 0
		var y := int(b[i]) if i < b.size() else 0
		if x != y:
			return x > y
	return true


## The first graphics card's values for `query`; [""] when that fails.
static func nvidia_smi(query: String) -> PackedStringArray:
	var out := []
	var code := OS.execute(system_exe("nvidia-smi.exe"), ["--query-gpu=" + query,
		"--format=csv,noheader,nounits"], out)
	var line := (String(out[0]) if code == 0 else "").get_slice("\n", 0)
	var values := PackedStringArray()
	for value in line.split(","):
		values.append(value.strip_edges())
	return values


## Windows' own program, not the one on PATH: Git ships a tar that cannot
## read zips.
static func system_exe(exe: String) -> String:
	return OS.get_environment("SystemRoot").replace("\\", "/") \
		+ "/System32/" + exe


## Items the installer cannot fetch: the user follows the link instead.
static func is_manual(item: Dictionary) -> bool:
	return item["kind"] == "system"


## Was the environment made for another folder than `project`? The backend.pth
## that `uv sync` writes holds the one it was made for.
static func moved(project: String, packages: String) -> bool:
	var was := FileAccess.get_file_as_string(packages + "/backend.pth")
	return _plain(was) != _plain(project)


static func _plain(dir: String) -> String:
	return dir.strip_edges().replace("\\", "/").trim_suffix("/").to_lower()


## Do the installed packages have the locked versions? Packages the lock
## leaves out on Windows are not looked for, only the backend's direct ones.
static func _packages_match(lock_path: String, dir: String) -> bool:
	var lock := FileAccess.get_file_as_string(lock_path).replace("\r", "")
	var locked := {}
	var re := RegEx.create_from_string(
		"(?m)^name = \"([^\"]+)\"\\nversion = \"([^\"]+)\"")
	for m in re.search_all(lock):
		locked.get_or_add(m.get_string(1), []).append(m.get_string(2))
	var installed := {}
	for sub in DirAccess.get_directories_at(dir):
		if sub.ends_with(".dist-info"):
			var parts := sub.trim_suffix(".dist-info").rsplit("-", true, 1)
			installed[parts[0].to_lower().replace("_", "-")] = parts[-1]
	for name in installed:
		if locked.has(name) and not locked[name].has(installed[name]):
			return false
	var own := lock.get_slice("name = \"backend\"", 1) \
		.get_slice("dependencies = [", 1).get_slice("\n]", 0)
	for m in RegEx.create_from_string("name = \"([^\"]+)\"").search_all(own):
		if not installed.has(m.get_string(1)):
			return false
	return true


## Where the item ends up, relative to the root; "" for a system component.
static func target(item: Dictionary) -> String:
	match String(item["kind"]):
		"python":
			return "backend/.venv"
		"archive", "newest-llama", "newest-python":
			return String(item["dest"])
	return String(item.get("path", ""))


## Every address the item is fetched from.
static func urls(item: Dictionary) -> PackedStringArray:
	if item.has("parts"):
		return PackedStringArray(item["parts"].map(
			func(p: Dictionary) -> String: return p["url"]))
	if item.has("urls"):
		return PackedStringArray(item["urls"])
	return PackedStringArray([item["url"]])


static func download_size(item: Dictionary) -> int:
	if item.has("parts"):
		return item["parts"].reduce(
			func(sum: int, p: Dictionary) -> int: return sum + int(p["size"]), 0)
	return int(item.get("size", 0))


static func find_on_path(file: String) -> String:
	for dir in OS.get_environment("PATH").split(";", false):
		var path := dir.replace("\\", "/").trim_suffix("/") + "/" + file
		if FileAccess.file_exists(path):
			return path
	return ""


static func file_size(path: String) -> int:
	var f := FileAccess.open(path, FileAccess.READ)
	return f.get_length() if f != null else 0


static func size_text(bytes: int) -> String:
	if bytes >= 1_000_000_000:
		return "%.1f GB" % (bytes / 1e9)
	return "%d MB" % maxi(1, roundi(bytes / 1e6))


static func time_text(seconds: float) -> String:
	if seconds < 60.0:
		return "%d s left" % ceili(seconds)
	if seconds < 3600.0:
		return "%d min left" % ceili(seconds / 60.0)
	return "%d h %d min left" % [int(seconds / 3600.0),
		int(fmod(seconds, 3600.0) / 60.0)]
