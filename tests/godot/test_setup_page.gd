extends SceneTree
# Headless test of the Setup page (R-23, R-24): two sections with red, yellow
# and green lights, where each file comes from and goes to, a download button
# per item, progress with the time left, resuming, damaged files, stopping,
# archives unpacked over an old version; then loading, a failed load and
# its retry, and Start Video Call, which hands the services to the Chat page.
# Files come from tests/godot/download_stub.py; nothing real is downloaded and
# everything is written to a scratch folder.
# Run: Godot --headless --path . --script res://tests/godot/test_setup_page.gd

const Requirements := preload("res://scripts/setup/requirements.gd")
const Supervisor := preload("res://scripts/process_supervisor.gd")
const Log := preload("res://scripts/log.gd")
const CallOptions := preload("res://scripts/ui/call_options.gd")
const AudioDevices := preload("res://scripts/ui/audio_devices.gd")

## Stands in for the Supervisor: the test decides what gets loaded.
class FakeServices extends Node:
	signal service_ready(name: String, ok: bool)
	signal service_detail(name: String, text: String)
	const LLAMA_PORT := 8080
	var states := {}
	var details := {}
	var starts := 0
	var stopped := []
	var start_llama := true
	var context_length := 8192
	var engines := {}
	func stop(n: String) -> void:
		stopped.append(n)
		states.erase(n)
	func start() -> void:
		starts += 1
		for n in states.keys():
			if not states[n]:
				states.erase(n)
	func report(n: String, ok: bool, why := "") -> void:
		details[n] = why
		service_detail.emit(n, why)
		states[n] = ok
		service_ready.emit(n, ok)

const PORT := 45131
const URL := "http://127.0.0.1:45131/"

var _failures := 0
var _page: Control
var _root := ProjectSettings.globalize_path("user://setup_test") + "/"
var _served := _root + "served/"
var _stub := -1
var _big := PackedByteArray()

func _initialize() -> void:
	OS.set_environment("TALKAVATAR_NO_SPAWN", "1")   # Start must not start them
	_run()

func _run() -> void:
	_remove(_root)
	DirAccess.make_dir_recursive_absolute(_served)
	_test_manifest()
	_test_texts()
	_test_python_packages()
	_test_driver()
	_test_own_uv()
	_test_licenses()
	_make_files()
	_stub = OS.create_process(ProjectSettings.globalize_path(
		"res://backend/.venv/Scripts/python.exe"), [ProjectSettings.globalize_path(
		"res://tests/godot/download_stub.py"), str(PORT), _served])
	await _until(_stub_up, "the file server is up")
	await _test_missing()
	await _test_damaged_and_unreachable()
	await _test_stop_and_resume()
	await _test_queue()
	await _test_backend_first()
	await _test_load_and_start()
	OS.kill(_stub)
	_remove(_root)
	print("TEST: Setup page %s" % ("OK" if _failures == 0
		else "FAIL (%d)" % _failures))
	quit(0 if _failures == 0 else 1)

## The real list names every file the Supervisor starts llama-server with.
func _test_manifest() -> void:
	var items := Requirements.load_items("res://" + Requirements.MANIFEST)
	var paths := []
	for item in items:
		if item["kind"] == "file":
			paths.append(item["path"])
		elif item["kind"] == "archive":
			for need in item["needs"]:
				paths.append(item["dest"] + "/" + need)
	for path in [Supervisor.LLAMA_EXE, Supervisor.LLM_MODEL,
			Supervisor.LLM_ENGRAM, Supervisor.LLM_MMPROJ]:
		_expect(paths.has(path), "%s is a requirement" % path)

	for item in items:
		_expect(item["section"] in ["dependencies", "models"]
			and (item["section"] == "models")
				== Requirements.target(item).begins_with("models/"),
			"%s is in the right section" % item["id"])

func _test_texts() -> void:
	_expect(Requirements.time_text(42.0) == "42 s left"
		and Requirements.time_text(61.0) == "2 min left"
		and Requirements.time_text(7500.0) == "2 h 5 min left", "time left")
	_expect(_page_script()._speed_text(2e6, 100_000_000)
		== ", 2.0 MB/s, 50 s left", "speed and time left")
	_expect(_page_script()._speed_text(0.0, 5) == "", "no guess without a speed")

func _page_script() -> GDScript:
	return load("res://scripts/setup.gd")

## Green for the tested driver or a newer one, yellow for an older one.
func _test_driver() -> void:
	var item := {"kind": "system", "dlls": [], "tested_version": "621.24"}
	for c in [["621.24", ""], ["621.30", ""], ["700.1", ""], ["1000.02", ""],
			["621.5", Requirements.OUTDATED], ["572.99", Requirements.OUTDATED]]:
		Requirements._driver = c[0]
		_expect(Requirements.problem(item, _root) == c[1],
			"driver %s: \"%s\"" % c)
	_expect(not Requirements.version_at_least("", "1.0"), "unknown: not newer")
	Requirements.forget()
	_expect(Requirements.driver_version().contains("."),
		"the real driver is %s" % Requirements.driver_version())

## Everything can be read before it is downloaded; the Python list names each
## installed package with its version.
## R-23: one on PATH, of any version, is not used.
func _test_own_uv() -> void:
	var path := OS.get_environment("PATH")
	for dir in ["elsewhere", "bin/uv"]:
		DirAccess.make_dir_recursive_absolute(_root + dir)
	_write(_root + "elsewhere/uv.exe", "x".to_utf8_buffer())
	OS.set_environment("PATH", _root + "elsewhere;" + path)
	_expect(Requirements.find_on_path("uv.exe") == _root + "elsewhere/uv.exe",
		"there is a uv on PATH")
	var items: Array = JSON.parse_string(FileAccess.get_file_as_string(
		"res://requirements.json"))["items"]
	var uv: Dictionary = items.filter(
		func(i: Dictionary) -> bool: return i["id"] == "uv")[0]
	_expect(Requirements.problem(uv, _root) == Requirements.MISSING,
		"but the app wants its own")
	_write(_root + "bin/uv/uv.exe", "x".to_utf8_buffer())
	_write(_root + "bin/uv/" + Requirements.MARKER,
		String(uv["build"]).to_utf8_buffer())
	_expect(Requirements.problem(uv, _root) == "", "which is then complete")
	DirAccess.remove_absolute(_root + "bin/uv/uv.exe")
	DirAccess.remove_absolute(_root + "bin/uv/" + Requirements.MARKER)
	OS.set_environment("PATH", path)

func _test_licenses() -> void:
	for item in Requirements.load_items("res://" + Requirements.MANIFEST):
		var all: Array = item.get("licenses", [])
		_expect(not all.is_empty() and all.all(func(l: Dictionary) -> bool:
			return l["name"] != "" and l["url"].begins_with("https://")),
			"%s has %d license links" % [item["id"], all.size()])
		if item["id"] != "python":
			continue
		var names := all.map(func(l: Dictionary) -> String: return l["name"])
		for sub in DirAccess.get_directories_at("res://" + item["packages"]):
			if not sub.ends_with(".dist-info") or sub.begins_with("backend-"):
				continue
			var label := sub.trim_suffix(".dist-info").to_lower() \
				.replace("_", "-").rsplit("-", true, 1)
			var want := "%s %s: " % [label[0], label[1]]
			_expect(names.any(func(n: String) -> bool:
				return n.begins_with(want)), "license of %s" % want)

## Yellow for Python: installed packages against the versions in uv.lock.
func _test_python_packages() -> void:
	var item := {"kind": "python", "path": "venv/run.exe", "lock": "uv.lock",
		"packages": "venv/site"}
	DirAccess.make_dir_recursive_absolute(_root + "venv/site/my_lib-1.0.dist-info")
	_expect(Requirements.problem(item, _root) == "missing", "no Python: missing")
	_write(_root + "venv/run.exe", "x".to_utf8_buffer())
	var lock := "[[package]]\nname = \"my-lib\"\nversion = \"%s\"\n\n" \
		+ "[[package]]\nname = \"backend\"\nversion = \"0.1.0\"\n" \
		+ "dependencies = [\n    { name = \"my-lib\", extra = [\"gpu\"] },%s\n]\n"
	_write(_root + "uv.lock", (lock % ["1.0", ""]).to_utf8_buffer())
	_set_up_in("D:/elsewhere/backend/")
	_expect(Requirements.problem(item, _root) == Requirements.MOVED,
		"set up in another folder: moved")
	_set_up_in(_root)
	_expect(Requirements.problem(item, _root) == "", "locked versions: ready")
	_write(_root + "uv.lock", (lock % ["1.1", ""]).to_utf8_buffer())
	_expect(Requirements.problem(item, _root) == Requirements.OUTDATED,
		"another version: not the latest")
	_write(_root + "uv.lock", (lock % ["1.0", "\n    { name = \"new\" },"])
		.to_utf8_buffer())
	_expect(Requirements.problem(item, _root) == Requirements.OUTDATED,
		"a package was added: not the latest")

## What `uv sync` leaves in the environment: the folder it was made for.
func _set_up_in(dir: String) -> void:
	_write(_root + "venv/site/backend.pth",
		(dir.replace("/", "\\") + "\n").to_utf8_buffer())

func _make_files() -> void:
	_big.resize(3_000_000)
	for i in range(0, _big.size(), 1000):
		_big[i] = i % 251
	_write(_served + "big.bin", _big)
	_write(_served + "small.bin", "hello".to_utf8_buffer())
	for n in ["one", "two"]:   # two zips that make up one program
		var zip := ZIPPacker.new()
		zip.open(_served + n + ".zip")
		zip.start_file("top/bin/%s.dll" % n)
		zip.write_file(n.to_utf8_buffer())
		zip.close_file()
		zip.close()
	# an older version with a file the new one does not have
	DirAccess.make_dir_recursive_absolute(_root + "bin/tool/bin")
	_write(_root + "bin/tool/bin/stale.dll", "x".to_utf8_buffer())
	_write(_root + "bin/tool/build.txt", "1".to_utf8_buffer())

func _file(id: String, file: String, url_path := "") -> Dictionary:
	return {"id": id, "section": "models", "name": id, "purpose": "test",
		"licenses": _licenses(1),
		"kind": "file",
		"path": "models/x/" + file, "size": _size(file), "sha256": _sha(file),
		"url": URL + (url_path if url_path != "" else file)}

func _licenses(count: int) -> Array:
	return range(count).map(func(i: int) -> Dictionary: return {
		"name": "License %d" % i, "url": "https://example.com/%d" % i})

func _tool() -> Dictionary:
	var parts := []
	for n in ["one.zip", "two.zip"]:
		parts.append({"url": URL + n, "size": _size(n), "sha256": _sha(n)})
	return {"id": "tool", "licenses": _licenses(2),
		"section": "dependencies", "name": "tool", "purpose": "test", "kind": "archive",
		"dest": "bin/tool", "build": "2", "strip": 1,
		"needs": ["bin/one.dll", "bin/two.dll"], "parts": parts}

func _open_page(items: Array) -> void:
	if _page != null:
		_page.free()
	_write(_root + "list.json", JSON.stringify({"items": items}).to_utf8_buffer())
	_page = load("res://scenes/setup.tscn").instantiate()
	_page.root = _root
	_page.manifest = _root + "list.json"
	root.add_child(_page)

func _test_missing() -> void:
	var extra := {"id": "extra", "section": "dependencies", "name": "extra", "purpose": "test",
		"kind": "system", "optional": true, "dlls": ["no-such.dll"],
		"urls": ["https://example.com/"]}
	_open_page([_file("small", "small.bin"), _tool(), extra])
	_expect(_page._start_btn.disabled, "Start is off while files are missing")
	_expect(_light("small") == _page.RED and _state("small") == "Not downloaded"
		and _button("small").text == "Download", "missing: red, Download")
	_expect(_light("tool") == _page.YELLOW and _state("tool") == "Not the latest"
		and _button("tool").text == "Update", "an old build: yellow, Update")
	_expect(_light("extra") == _page.RED and _state("extra").contains("optional")
		and _hover("extra").contains("no-such.dll")
		and _button("extra").text == "Website",
		"a missing DLL: red, its website")
	var texts := _page.find_children("*", "Label", true, false).map(
		func(l: Label) -> String: return l.text)
	_expect(texts.find("Dependencies") < texts.find("tool")
		and texts.find("tool") < texts.find("Models")
		and texts.find("Models") < texts.find("small"), "two sections")
	for path in ["models/x/small.bin", "bin/tool"]:
		_expect(_hover(path.get_file().get_basename()).contains(
			"To: " + (_root + path).replace("/", "\\")),
			"the place on disk is under the mouse: %s" % path)
	_expect(_hover("tool").contains("From: " + URL + "one.zip")
		and _hover("tool").contains("From: " + URL + "two.zip")
		and _hover("small").contains("From: " + URL + "small.bin")
		and _hover("small").contains("About: test"),
		"so are every address and the description")
	_expect(not texts.any(func(t: String) -> bool: return t.contains(URL)),
		"and none of it clutters the page")
	_test_legend()
	_test_card()
	await _test_mouse_over()
	_test_license_links()
	_test_credits()
	_expect(texts.has("0 of 2 ready") and texts.has("0 of 1 ready"),
		"each section counts what is ready")
	for size in [Vector2i(760, 600), Vector2i(960, 1040), Vector2i(1280, 1360),
			Vector2i(1110, 800), Vector2i(3440, 700), Vector2i(760, 1400),
			Vector2i(960, 1040)]:
		await _check_fits(size)
	_page._download_btn.pressed.emit()
	_expect(_page._start_btn.disabled, "Start is off during the download")
	await _until(_idle, "the download ends")
	_expect(_bytes("models/x/small.bin") == "hello".to_utf8_buffer(),
		"the file is in models/")
	_expect(_bytes("bin/tool/bin/one.dll") == "one".to_utf8_buffer()
		and _bytes("bin/tool/bin/two.dll") == "two".to_utf8_buffer(),
		"both archives are unpacked")
	_expect(not FileAccess.file_exists(_root + "bin/tool/bin/stale.dll"),
		"nothing of the old version is left")
	_expect(DirAccess.get_files_at(_root + "bin/downloads").is_empty(),
		"the archives are deleted")
	_expect(_light("small") == _page.GREEN and _light("tool") == _page.GREEN
		and _state("tool") == "Ready" and not _button("tool").visible,
		"both are green now, without a button")
	for row in _page._rows.values():
		row.slot.visible = false
	_page._credits.show_button_column(false)
	await _check_license_column("without buttons")
	_page.check()
	_expect(_page._complete, "everything is here; an optional item does not count")
	_expect(_page._start_btn.disabled, "Start waits for the models")
	_expect(_page._download_btn.disabled, "nothing left to download")

## What the colors mean stands above the dependencies, on the right.
func _test_legend() -> void:
	var legend: HBoxContainer = _page._legend
	_expect(legend.get_index() == 0 and legend.get_parent() == _page._list
		and legend.alignment == BoxContainer.ALIGNMENT_END,
		"the key is above the dependencies, to the right")
	_expect(legend.find_children("*", "Label", true, false).map(
		func(l: Label) -> String: return l.text)
		== ["Not downloaded", "Not the latest", "Ready"], "three colors")
	_expect(_page.find_children("*", "Button", true, false).all(
		func(b: Button) -> bool: return b.text != "Check again"),
		"there is no Check again")

## The card under the mouse is as big as its text, however long that is.
func _test_card() -> void:
	var card: Control = _page._rows["tool"]._make_custom_tooltip("")
	root.add_child(card)
	card.size = card.get_combined_minimum_size()
	var texts := card.find_children("*", "Label", true, false).map(
		func(l: Label) -> String: return l.text)
	_expect(texts.has(URL + "two.zip") and texts.has("not the latest"),
		"the card names address and status")
	_expect(card.size.x < 640 and card.size.y > 100, "its size: %s" % card.size)
	card.free()

## The mouse rests on a row: the card opens by itself.
func _test_mouse_over() -> void:
	root.size = Vector2i(1280, 1040)
	await process_frame
	await process_frame
	var row: Control = _page._rows["small"]
	var move := InputEventMouseMotion.new()
	move.position = row.get_global_rect().position + Vector2(60, 14)
	move.global_position = move.position
	root.push_input(move)
	await _until(func() -> bool: return _tooltip_labels().has(
		URL + "small.bin"), "the card opens under the mouse", 3_000)
	move = InputEventMouseMotion.new()
	move.position = Vector2(5, 5)
	move.global_position = move.position
	root.push_input(move)

func _tooltip_labels() -> Array:
	var out := []
	for popup in root.find_children("*", "PopupPanel", true, false):
		for l: Label in popup.find_children("*", "Label", true, false):
			out.append(l.text)
	return out

## R-30: CC BY wants the maker with a link, the license with a link, and that
## the avatars were modified (under the mouse); nothing in the app goes
## without a license.
func _test_credits() -> void:
	var card: Control = _page._list.get_node("Credits")
	var avatars: Control = card.parts[0]
	var text := "\n".join(card.find_children("*", "Label", true, false).map(
		func(l: Label) -> String: return l.text))
	_expect(text.contains("Avatars: \"Nova\" and \"Ember\"")
		and not text.contains("John") and not text.contains("Modified")
		and avatars.tooltip_text.contains("Modified")
		and avatars.tooltip_text.contains("mouth shapes"),
		"the avatars are credited, modified under the mouse: %s"
		% text.left(200))
	var note: Label = avatars._make_custom_tooltip(avatars.tooltip_text)
	_expect(note.custom_minimum_size.x <= 480
		and note.custom_minimum_size.y > 20, "which wraps")
	note.free()
	for part in card.parts:
		_expect(part.license.text == "License" and part.license.tooltip_text
			.begins_with("Read the license: "), "its license looks as above")
	var uris := card.find_children("*", "LinkButton", true, false).map(
		func(l: LinkButton) -> String: return l.uri)
	_expect(uris.has("https://vtubeme.com")
		and uris.has("https://creativecommons.org/licenses/by/4.0/"),
		"with links to VTubeMe and the license")
	_expect(uris.size() == card.PARTS.size() * 2 and uris.all(
		func(u: String) -> bool: return u.begins_with("https://")),
		"every part links its maker and its license")


func _test_license_links() -> void:
	var one: LinkButton = _page._rows["small"].license
	_expect(one.text == "License" and one.uri == "https://example.com/0",
		"one license is a link")
	var more: LinkButton = _page._rows["tool"].license
	_expect(more.text == "Licenses" and more.uri == ""
		and more.get_node("Menu").item_count == 2, "several are a list")

## "License" stands in one column in all three sections, with the column of
## buttons and without it.
func _check_license_column(when: String) -> void:
	await process_frame
	await process_frame
	var links: Array = _page._rows.values().map(
		func(r: Control) -> Control: return r.license)
	links.append_array(_page._credits.parts.map(
		func(p: Control) -> Control: return p.license))
	var at := {}
	for link: Control in links:
		if link.visible:
			at[roundi(link.global_position.x)] = true
	_expect(at.size() == 1, "the licenses are in line %s: %s" % [when, at.keys()])

## Nothing may stick out of the window, and no text may be squeezed or run
## into its neighbor, whatever the size of the window.
func _check_fits(size: Vector2i) -> void:
	root.size = size
	await process_frame
	await process_frame
	var out := []
	for c: Control in _page.find_children("*", "Control", true, false):
		var r := c.get_global_rect()
		if c.is_visible_in_tree() and (r.position.x < 0 or r.end.x > size.x + 0.5
				or (c is Button and not _page._columns.is_ancestor_of(c)
					and r.end.y > size.y)):   # the columns scroll
			out.append(c.name)
	for id in _page._rows:
		var row: Control = _page._rows[id]
		if row.state.size.x < row.state.get_combined_minimum_size().x \
				or row.get_global_rect().size.x > _page.MAX_WIDTH:
			out.append(id)
	_expect(out.is_empty(), "the page fits %s %s" % [size, out])
	var all: Control = _page._columns
	_expect(absf(all.get_global_rect().get_center().x - size.x / 2.0) < 8.0,
		"and is centered (%s)" % all.get_global_rect())
	# two columns, or the user's one on top
	var list: Rect2 = _page._list.get_global_rect()
	var side: Rect2 = _page._side.get_global_rect()
	_expect((side.position.x >= list.end.x and side.position.y == list.position.y)
		if size.x >= 1110 else side.end.y <= list.position.y,
		"list at %s, audio, video and avatar at %s" % [list, side])
	await _check_license_column("at %s" % size)
	_expect(_page._start_btn.get_global_rect().end.y <= size.y
		and _page.get_node("Margin/Page/Scroll").size.y >= 200,
		"with room for the list (%d px)"
		% _page.get_node("Margin/Page/Scroll").size.y)

func _test_damaged_and_unreachable() -> void:
	var bad := _file("bad", "small.bin")
	bad["path"] = "models/x/bad.bin"
	bad["sha256"] = "0".repeat(64)
	_open_page([bad])
	_page._download_btn.pressed.emit()
	await _until(_idle, "the damaged download ends")
	_expect(_note("bad").contains("checksum"),
		"the row says why: %s" % _note("bad"))
	_expect(not FileAccess.file_exists(_root + "models/x/bad.bin")
		and not FileAccess.file_exists(_root + "models/x/bad.bin.part"),
		"a damaged file is not kept")
	_expect(not _page._complete, "so nothing is loaded")
	bad["url"] = URL + "gone.bin"
	_open_page([bad])
	_page._download_btn.pressed.emit()
	await _until(_idle, "the refused download ends", 40_000)
	_expect(_note("bad").contains("404"),
		"a refused download is explained: %s" % _note("bad"))
	_expect(not _page._download_btn.disabled, "and can be tried again")

func _test_stop_and_resume() -> void:
	_open_page([_file("big", "big.bin", "slow/big.bin")])
	var part := _root + "models/x/big.bin.part"
	_page._download_btn.pressed.emit()
	await _until(func() -> bool: return Requirements.file_size(part) > 500_000,
		"part of the file arrives")
	await _until(func() -> bool: return _note("big").contains(" left"),
		"the time left is shown")
	print("TEST: row \"%s\", page \"%s\"" % [_note("big"), _page._summary.text])
	_expect(_page._rows["big"]["bar"].visible
		and _page._rows["big"]["bar"].value > 0
		and _note("big").contains("MB/s") and _note("big").contains("%"),
		"with progress and speed")
	_expect(_page._total_bar.visible and _page._total_bar.value > 0
		and _page._summary.text.contains(" left"), "also for everything")
	_page._download_btn.pressed.emit()   # now "Stop"
	await _until(_idle, "the download stops")
	var kept := Requirements.file_size(part)
	_expect(kept > 0 and kept < _big.size(), "what arrived is kept")
	_expect(_note("big").begins_with("Stopped"), "the row says so")
	_page._download_btn.pressed.emit()
	await _until(_idle, "the download goes on")
	_expect(_bytes("models/x/big.bin") == _big, "the file is whole")
	_expect(FileAccess.get_file_as_string(_served + "requests.log").contains(
		"/slow/big.bin bytes=%d-" % kept), "only the rest was fetched")

## Row buttons add to a running download; a failed row can be tried again
## meanwhile, and does not hold back the others.
func _test_queue() -> void:
	DirAccess.remove_absolute(_root + "models/x/big.bin")
	DirAccess.remove_absolute(_root + "models/x/small.bin")
	var bad := _file("bad", "small.bin")
	bad["path"] = "models/x/bad.bin"
	bad["sha256"] = "0".repeat(64)
	_open_page([_file("big", "big.bin", "slow/big.bin"),
		_file("small", "small.bin"), bad])
	_button("bad").pressed.emit()
	_button("big").pressed.emit()
	_button("small").pressed.emit()
	_expect(_button("big").text == "Waiting" and _button("big").disabled
		and _button("bad").text == "Working", "the rows say who is next")
	await _until(func() -> bool: return _note("bad").begins_with("Failed"),
		"the bad one fails")
	_button("bad").pressed.emit()
	_expect(_page._installer.has("bad"), "it can be tried again meanwhile")
	await _until(_idle, "the queue ends", 40_000)
	_expect(_light("big") == _page.GREEN and _light("small") == _page.GREEN
		and _light("bad") == _page.RED, "the others are there")

## R-24, R-28: the backend runs, still without models, as soon as its packages
## are here, and not while they are replaced.
func _test_backend_first() -> void:
	OS.set_environment("TALKAVATAR_NO_SPAWN", "")
	DirAccess.remove_absolute(_root + "venv/run.exe")
	DirAccess.remove_absolute(_root + "models/x/small.bin")
	_write(_root + "uv.lock", "".to_utf8_buffer())
	var fake := FakeServices.new()
	root.add_child(fake)
	_open_page([_file("small", "small.bin"), {"id": "python",
		"section": "dependencies", "name": "Python packages", "purpose": "test",
		"kind": "python", "path": "venv/run.exe", "lock": "uv.lock",
		"packages": "venv/site", "size": 1, "urls": ["https://example.com/"],
		"licenses": _licenses(1)}])
	_page.services = fake
	await process_frame
	_expect(fake.starts == 0 and _page._call._self_view.offline_text.contains(
		"Python packages"), "without its packages the card says what is missing")
	_write(_root + "venv/run.exe", "x".to_utf8_buffer())
	_set_up_in("D:/elsewhere/backend/")
	_look_again()
	await process_frame
	_expect(fake.starts == 0 and _light("python") == _page.RED
		and _button("python").text == "Download" and not _page._complete,
		"moved after setup: red, Download, and the backend is not started")
	_set_up_in(_root)
	_look_again()
	await process_frame
	_expect(fake.starts > 0 and not fake.start_llama,
		"then the backend starts by itself, the language model does not")
	var link: Node = _page._call._tts
	_expect(not link.is_inside_tree(), "no link before it is up")
	fake.report("backend", true)
	_expect(link.is_inside_tree() and not link._load_wanted
		and not _page._loading and _page._start_btn.disabled,
		"the card links up; with a model missing nothing is loaded")
	_page._installer.item_started.emit("python")
	_expect(fake.stopped == ["backend"], "it stops while its files are replaced")
	fake.report("backend", false, "missing file")
	var starts := fake.starts
	_page.check()
	_look_again()
	await process_frame
	_expect(fake.starts == starts, "one that fails is not started in a circle")
	_expect(_page._call._self_view.offline_text.contains("missing file"),
		"but explained")
	_expect(_page._start_btn.text == "Try again"
		and not _page._start_btn.disabled, "Try again lights up")
	_page._start_btn.pressed.emit()
	await process_frame
	_expect(fake.starts > starts and _page._start_btn.disabled
		and _page._start_btn.text == "Start Video Call", "and does so")
	fake.report("backend", true)
	_write(_root + "models/x/small.bin", "hello".to_utf8_buffer())
	_page._installer.finished.emit()
	await process_frame
	_expect(fake.start_llama and link._load_wanted and _page._loading,
		"with the last file here all models are loaded, without a click")
	_page.free()
	_page = null
	fake.free()
	OS.set_environment("TALKAVATAR_NO_SPAWN", "1")

func _test_load_and_start() -> void:
	# One file for both pages, as in the app
	OS.set_environment("TALKAVATAR_SETTINGS", _root + "settings.json")
	OS.set_environment("TALKAVATAR_NO_SPAWN", "")
	_open_page([_file("small", "small.bin"), _tool()])
	var fake := FakeServices.new()
	fake.name = Supervisor.SHARED
	root.add_child(fake)
	_expect(fake.starts == 0, "the page is drawn first")
	await process_frame
	_expect(_page.services == fake and fake.starts == 1 and fake.start_llama
		and _page._loading and _page._start_btn.disabled,
		"then the services start by themselves")
	_expect(_page._total_bar.visible and _page._total_bar.indeterminate
		and _page._start_btn.text == "Start Video Call", "with a progress bar: %s"
		% _page._summary.text)
	_test_call_card()
	var link: Node = _page._call._tts
	fake.report("backend", true)
	_expect(link._load_wanted and not _page._summary.text.contains("ready"),
		"and asks the backend for its models")
	link._on_text_frame('{"type": "models", "state": "loading"}')
	link._on_text_frame('{"type": "models", "state": "ready"}')
	_expect(_page._start_btn.disabled and _page._summary.text.contains(
		"voice and speech-to-text: ready"), "one is not enough: %s"
		% _page._summary.text)
	fake.report("llama-server", false, "out of memory")
	_expect(_page._summary.text.contains("language model (out of memory)")
		and not _page._loaded, "a failure is explained: %s"
		% _page._summary.text)
	_page.check()
	await process_frame
	_expect(fake.starts == 1 and not _page._start_btn.disabled
		and _page._start_btn.text == "Try again"
		and _page._start_btn.theme_type_variation == "PrimaryButton",
		"and not repeated in a circle: Try again lights up")
	_page._start_btn.pressed.emit()
	await process_frame
	_expect(fake.starts == 2 and _page._loading and _page._start_btn.disabled,
		"which tries again")
	link._on_text_frame(
		'{"type": "models", "state": "failed", "message": "no memory"}')
	fake.report("llama-server", true)
	_expect(_page._summary.text.contains("speech-to-text (no memory)")
		and fake.stopped == ["backend"],
		"so are speech models that do not load: %s" % _page._summary.text)
	_expect(not link._load_wanted, "the fresh backend does not try them again")
	_page._start_btn.pressed.emit()
	await process_frame
	link._on_text_frame('{"type": "models", "state": "ready"}')
	_page._call._tts.mic_list_received.emit([{"name": "Mic One", "default": true},
		{"name": "Mic Two", "default": false}])
	var mics: OptionButton = _page._call._audio._mic_picker
	_expect(mics.item_count == 3, "the microphones are listed")
	mics.item_selected.emit(2)
	link.camera_list_received.emit([{"index": 0, "name": "Front"},
		{"index": 1, "name": "Desk"}])
	var cameras: OptionButton = _page._call._cameras._picker
	cameras.select(1)
	cameras.item_selected.emit(1)
	_expect(link._vision["camera"] == 1 and link._vision["source"] == "webcam",
		"another camera is used at once")
	_page._avatar.select_avatar(1)
	_expect(not _page._start_btn.disabled
		and _page._start_btn.theme_type_variation == "PrimaryButton",
		"Start lights up: %s" % _page._summary.text)
	# R-39: another context length loads Qwen4 again, once the settings close
	var window: Control = _page._settings_window
	_page._show_settings(true)
	_page._call.settings().set_value("context", "length", 16384)
	var before := fake.starts
	_expect(fake.starts == before and _page._loaded, "not at every choice")
	_page._show_settings(false)
	_expect(not window.visible and fake.context_length == 16384
		and fake.starts == before + 1 and fake.stopped.has("llama-server")
		and _page._loading, "Qwen4 is loaded with another context")
	fake.report("llama-server", true)
	link._on_text_frame('{"type": "models", "state": "ready"}')
	_expect(_page._loaded, "and the call can start again")
	_page._show_settings(true)
	_page._show_settings(false)
	_expect(fake.starts == before + 1, "only when the length changed")
	_test_advanced(fake, link)
	fake.stopped.clear()
	fake.report("llama-server", false, "stopped")
	_expect(_page._start_btn.text == "Try again" and not _page._loaded,
		"a service that dies takes that back")
	fake.report("llama-server", true)
	_expect(_page._start_btn.text == "Start Video Call", "until it is there again")
	_test_places(link)
	await _test_settings()
	await _test_update_while_loaded(fake)
	var log_file := Log._path
	_expect(link._vision["source"] == "webcam", "the camera is on")
	_page._start_btn.pressed.emit()
	_expect(link._vision["source"] == "webcam" and not link.is_inside_tree(),
		"Setup leaves the camera on for the call")
	await _until(_main_is_open, "Start opens the Chat page")
	_expect(Log._path == log_file, "both pages write one log")
	if current_scene != null:
		await process_frame
		_expect(is_instance_valid(fake) and current_scene._supervisor == fake
			and current_scene.get_node_or_null("Supervisor") == null,
			"the Chat page takes over the loaded services")
		_expect(current_scene._settings_panel.shows("webcam"),
			"the camera is on, as chosen")
		_expect(current_scene._voice_opts()["device"] == "Mic Two",
			"with the chosen microphone")
		_expect(current_scene._tts._vision["camera"] == 1
			and current_scene._settings_panel.user_name() == "Ada Lovelace",
			"camera and name")
		_expect(current_scene.get_node("Avatar").scene_file_path.contains(
			"woman_v2") and current_scene._voice_opts()["voice"] == "af_heart",
			"and the chosen avatar")
		_expect(root.get_child(-1) == fake, "which stop before the log closes")
		_page.free()
		await _test_end_call(fake, log_file)
	fake.free()
	OS.set_environment("TALKAVATAR_NO_SPAWN", "1")
	OS.set_environment("TALKAVATAR_SETTINGS", "")

## R-38: a newer llama.cpp and another model are tried out before the call can
## start; what does not work is not used any more.
func _test_advanced(fake: FakeServices, link: Node) -> void:
	var settings: Object = _page._call.settings()
	var advanced: Control = _page._settings_window.advanced
	_write_text("bin/llama.cpp-newest/build.txt", "b99-cuda12.4")
	_make_model("Other", "other.gguf")
	_make_model("Other", "mmproj.gguf", true)
	_make_model("Blind", "blind.gguf")
	_page._show_settings(true)
	_expect(not advanced._rows.visible, "off at first")
	_page._settings_window.controls["advanced/enabled"].button_pressed = true
	var models: OptionButton = advanced.pickers["model"]
	_expect(advanced._rows.visible and models.item_count == 3
		and models.is_item_disabled(1) and not models.is_item_disabled(2),
		"the models are offered, not one that cannot see")
	models.select(2)
	models.item_selected.emit(2)
	advanced.pickers["newest-llama"].select(1)
	advanced.pickers["newest-llama"].item_selected.emit(1)
	fake.stopped.clear()
	var starts := fake.starts
	_page._show_settings(false)
	_expect(fake.stopped == ["llama-server"] and fake.starts == starts + 1
		and fake.engines["llama"] == "b99-cuda12.4"
		and fake.engines["model"] == "models/Other/other.gguf"
		and fake.engines["mmproj"] == "models/Other/mmproj.gguf",
		"both are loaded: %s" % fake.engines)
	link._on_text_frame('{"type": "models", "state": "ready"}')
	fake.report("llama-server", true)
	_expect(_page._checking > 0 and _page._start_btn.disabled,
		"and tried out first")
	link._on_text_frame('{"type": "checked", "speech": "", "llm": ""}')
	_expect(_page._loaded and _page._checking == 0, "they work")
	_page._show_settings(true)
	_page._show_settings(false)
	_expect(_page._loaded, "nothing is loaded again")
	# A newer llama.cpp that does not work: the model that did is kept
	_write_text("bin/llama.cpp-newest/build.txt", "b100-cuda12.4")
	_page._show_settings(true)
	_page._show_settings(false)
	link._on_text_frame('{"type": "models", "state": "ready"}')
	fake.report("llama-server", true)
	link._on_text_frame('{"type": "checked", "speech": "", "llm": "is blind"}')
	_expect(_page._loading and fake.engines["llama"] == ""
		and fake.engines["model"] != ""
		and not settings.settings["advanced"]["llama"],
		"the tested llama.cpp is used again: %s" % fake.engines)
	link._on_text_frame('{"type": "models", "state": "ready"}')
	fake.report("llama-server", false, "no memory")
	_expect(fake.engines["model"] == "" and _page._loading,
		"and the tested model when that does not start")
	link._on_text_frame('{"type": "models", "state": "ready"}')
	fake.report("llama-server", true)
	_expect(_page._loaded and _page._summary.text.contains("other.gguf")
		and _page._summary.text.contains("no memory"),
		"which the page says: %s" % _page._summary.text)
	_page._fell_back = ""
	settings.set_value("advanced", "enabled", false)


func _write_text(path: String, text: String) -> void:
	DirAccess.make_dir_recursive_absolute((_root + path).get_base_dir())
	var f := FileAccess.open(_root + path, FileAccess.WRITE)
	f.store_string(text)
	f.close()


## The start of a GGUF file.
func _make_model(folder: String, file: String, eyes := false) -> void:
	_write_text("models/%s/%s" % [folder, file], "")
	var f := FileAccess.open("%smodels/%s/%s" % [_root, folder, file],
		FileAccess.WRITE)
	f.store_buffer("GGUF".to_ascii_buffer())
	f.store_32(3)
	f.store_64(0)
	f.store_64(4)
	_put(f, "general.architecture")
	f.store_32(8)
	_put(f, "clip" if eyes else "llama")
	_put(f, "general.tags")
	f.store_32(9)
	f.store_32(8)
	f.store_64(2)
	_put(f, "a")
	_put(f, "b")
	_put(f, "clip.has_vision_encoder" if eyes else "llama.context_length")
	f.store_32(7 if eyes else 4)
	if eyes:
		f.store_8(1)
	else:
		f.store_32(4096)
	_put(f, "tokenizer.ggml.model")
	f.close()


func _put(f: FileAccess, text: String) -> void:
	f.store_64(text.length())
	f.store_buffer(text.to_utf8_buffer())


## R-24: where each model runs, and a warning for what is not on the graphics
## card although it should be.
func _test_places(link: Node) -> void:
	_expect(_page._places.is_empty() and _state("small") == "Ready"
		and _page._summary.text.begins_with("Everything is loaded"),
		"nothing is claimed before the backend has looked")
	# the limit of the real list; this page's short one has no Qwen4
	var real := {}
	for item in Requirements.load_items("res://" + Requirements.MANIFEST):
		real[item["id"]] = item
	_expect(_page._qwen_needs == 0, "no Qwen4 on this list")
	_page._qwen_needs = _page.qwen_needs(real)
	var gib := 1073741824.0
	_places(link, "gpu", false, "gpu", false, int(10.09 * gib))
	_expect(_place("kokoro") == "Graphics card" and _place("stt") == "Graphics card"
		and _place("qwen") == "Graphics card" and _place("mmproj") == "Graphics card"
		and _place("engram") == "Memory (RAM)" and _place("vad") == "Graphics card"
		and _page._places["engram"][0] == _page.GREEN
		and _page._misplaced.is_empty()
		and _page._summary.text.begins_with("Everything is loaded"),
		"all as intended: %s" % _page._summary.text)
	_places(link, "cpu", true, "cpu", false, int(10.09 * gib))
	_expect(_place("kokoro") == "Processor" and _page._places["kokoro"][0]
		== _page.YELLOW and _page._misplaced.keys() == ["kokoro"]
		and _page._summary.text.contains("Kokoro runs on the processor")
		and not _page._summary.text.contains("Everything is loaded")
		and not _page._start_btn.disabled,
		"a fallback is a warning, the call can start: %s" % _page._summary.text)
	link._on_text_frame(JSON.stringify({"type": "places",
		"kokoro": {"device": "gpu", "fell_back": false},
		"stt": {"device": "gpu", "fell_back": false},
		"vad": {"device": "cpu", "fell_back": true}}))
	_expect(_page._places["vad"][0] == _page.YELLOW
		and _page._misplaced.keys() == ["vad"]
		and _page._summary.text.contains("Silero runs on the processor"),
		"so is Silero: %s" % _page._summary.text)
	_places(link, "cpu", true, "cpu", false, int(10.09 * gib))
	_expect(_place("stt") == "Processor" and _page._places["stt"][2]
		== "As chosen", "the processor by choice is none")
	link._on_text_frame(JSON.stringify({"type": "places",
		"kokoro": {"device": "gpu", "fell_back": false},
		"stt": {"device": "cpu", "fell_back": true},
		"vad": {"device": "gpu", "fell_back": false}}))
	_expect(_page._misplaced.keys() == ["stt"] and _place("qwen")
		== "Graphics card", "a changed setting shows, Qwen4 stays as it was")
	_places(link, "gpu", false, "none", false, int(10.09 * gib))
	_expect(_place("stt") == "Not loaded" and _page._summary.text.contains(
		"Cohere did not load, so the microphone cannot be used"),
		"missing speech-to-text is not called loaded: %s" % _page._summary.text)
	_places(link, "gpu", false, "gpu", false, 0)
	_expect(_place("qwen") == "Processor" and _page._summary.text.contains(
		"Qwen4 runs on the processor"), "Qwen4 not on the card: %s"
		% _page._summary.text)
	_places(link, "gpu", false, "gpu", false, int(9.25 * gib))
	_expect(_place("mmproj") == "Partly processor" and _page._summary.text
		.contains("Qwen4 runs partly on the processor"),
		"without its picture encoder: %s" % _page._summary.text)
	_places(link, "gpu", false, "gpu", false, -1)
	_expect(not _page._places.has("qwen") and _page._misplaced.is_empty(),
		"no claim and no alarm when the memory cannot be read")
	# in the row itself: the light stays about the files
	_page._places["small"] = [_page.YELLOW, "Processor", "because"]
	_page.check()
	_expect(_state("small") == "Processor" and _light("small") == _page.GREEN
		and _page._rows["small"].details().back() == ["Status", "because"],
		"the row says it, its card says why")
	_page._qwen_needs = 0
	_page._forget_places()
	_page.check()
	_expect(_state("small") == "Ready", "until it is loaded anew")

func _places(link: Node, kokoro: String, kokoro_fell: bool, stt: String,
		stt_fell: bool, held: int) -> void:
	link._on_text_frame(JSON.stringify({"type": "places", "llm_bytes": held,
		"kokoro": {"device": kokoro, "fell_back": kokoro_fell},
		"stt": {"device": stt, "fell_back": stt_fell},
		"vad": {"device": "gpu", "fell_back": false}}))

func _place(id: String) -> String:
	return _page._places[id][1] if _page._places.has(id) else ""

## An update needs the files that are in use: the services stop for it, and
## everything is loaded again afterwards.
func _test_update_while_loaded(fake: Node) -> void:
	_expect(_page._loaded and _page._total_bar.visible == false, "loaded, no bar")
	_write(_root + "bin/tool/build.txt", "1".to_utf8_buffer())
	_look_again()
	await process_frame
	_expect(_page._loaded and _button("tool").text == "Update"
		and not _button("tool").disabled, "an update is offered meanwhile")
	fake.stopped.clear()
	_button("tool").pressed.emit()
	_expect(fake.stopped.has("backend") and fake.stopped.has("llama-server")
		and not _page._loaded and _page._start_btn.disabled,
		"it stops the services first")
	await _until(_idle, "the update ends")
	await process_frame
	_expect(_light("tool") == _page.GREEN and _page._loading,
		"then the models load again")
	fake.report("backend", true)
	fake.report("llama-server", true)
	_page._call._tts._on_text_frame('{"type": "models", "state": "ready"}')
	_expect(not _page._start_btn.disabled, "and the call can start")
	fake.stopped.clear()

## R-20: End call, pressed while the screen is shared, leads back to a Setup
## page with the models still loaded and the choices as they were.
func _test_end_call(fake: Node, log_file: String) -> void:
	var chat := current_scene
	fake.stopped.clear()
	chat._settings_panel.set_shown("desktop", true)
	_expect(not chat.get_node("UI/Root/BarBg/Bar/End").visible
		and not chat._full_window.is_empty(), "small while sharing")
	chat._tts._mic_wanted = true   # unmuted during the call
	chat._on_end()
	_expect(chat._full_window.is_empty() and chat._tts._vision["source"] == "webcam"
		and chat._tts._vision["self_view"],
		"End call brings the window back and leaves the camera on")
	await _until(_setup_is_open, "the Setup page is back")
	await process_frame
	await process_frame
	var page: Control = current_scene
	_expect(not page.manifest.is_empty() and Log._path == log_file
		and Log._file != null, "it goes on with the same log")
	_expect(page.services == fake and root.get_child(-1) == fake,
		"it finds the services, which still stop first")
	page._call._tts._on_text_frame('{"type": "models", "state": "ready"}')
	_expect(fake.stopped.is_empty() and not page._start_btn.disabled,
		"nothing was stopped, the next call can start at once")
	_expect(not CallOptions.muted and CallOptions.camera_on
		and page._call._settings.shows("webcam"),
		"microphone and camera are as they were in the call")
	_expect(page._avatar._gender.selected == 1
		and page._call._settings.vision_opts()["camera"] == 1,
		"so are the avatar and which camera")
	page.free()

## R-28: how to join the call, chosen before anything is loaded.
func _test_call_card() -> void:
	var row: Node = _page._call.get_node("Lines/Row")
	var view: Control = row.get_node("Tile/SelfView")
	_expect(row.get_node("Buttons/Mic/Label").text == "Mute" and not CallOptions.muted
		and row.get_node("Buttons/Camera/Label").text == "Stop camera"
		and row.get_node("Buttons/Mic/Button").theme_type_variation == "RoundOn"
		and row.get_node("Buttons/Camera/Button").theme_type_variation == "RoundOn"
		and not view.get_node("Initials").visible,
		"unmuted and with the camera by default")
	row.get_node("Buttons/Mic/Button").pressed.emit()
	_expect(CallOptions.muted and row.get_node("Buttons/Mic/Label").text == "Unmute"
		and row.get_node("Buttons/Mic/Button").theme_type_variation == "RoundOff",
		"join muted")
	row.get_node("Buttons/Camera/Button").pressed.emit()
	_expect(not CallOptions.camera_on and view.get_node("Initials").visible,
		"join without the camera")
	row.get_node("Buttons/Camera/Button").pressed.emit()
	_expect(CallOptions.camera_on
		and row.get_node("Buttons/Camera/Button").theme_type_variation == "RoundOn"
		and not view.get_node("Initials").visible
		and view.get_node("PreviewText").text.contains("Starting the camera"),
		"the camera's tile, before the backend is up")
	var link: Node = _page._call._tts
	link.camera_list_received.emit([])
	var button: Button = row.get_node("Buttons/Camera/Button")
	_expect(button.disabled and not CallOptions.shows_camera()
		and row.get_node("Buttons/Camera/Label").text == "No camera"
		and view.get_node("Initials").visible, "no camera: it cannot be used")
	link.camera_list_received.emit([{"index": 0, "name": "Front"}])
	_expect(not button.disabled and CallOptions.shows_camera()
		and link._vision["source"] == "webcam", "one is plugged in: it is on")
	button.pressed.emit()
	link.camera_list_received.emit([])
	link.camera_list_received.emit([{"index": 0, "name": "Front"}])
	_expect(not CallOptions.shows_camera() and link._vision["source"] == "off",
		"not if the user had switched it off")
	button.pressed.emit()
	link.server_disconnected.emit()
	_expect(CallOptions.shows_camera() and not _page._call._wants_picture(),
		"no camera is opened before they are listed")
	link.camera_list_received.emit([{"index": 0, "name": "Front"}])
	_expect(_page._call._wants_picture(), "then it is")
	var name_edit: LineEdit = row.get_node("Devices/NameRow/NameEdit")
	_expect(name_edit.text == "User", "the name is asked for here, too")
	name_edit.text_changed.emit("Ada Lovelace")
	_expect(view.get_node("Initials/Label").text == "AL", "initials at once")
	var location: LineEdit = row.get_node("Devices/LocationRow/LocationEdit")
	location.text_changed.emit("Singapore")
	_expect(_page._call.settings().location() == "Singapore"
		and _page._call.settings().full_prompt().contains("is in Singapore:"),
		"and the location")
	var language: OptionButton = row.get_node("Devices/LanguageRow/LanguagePicker")
	language.item_selected.emit(3)
	_expect(_page._call.settings().user_language() == "ja", "and the language")
	language.item_selected.emit(0)
	var speakers: AudioDevices = _page._call._audio
	speakers.populate_output_picker(PackedStringArray(["Default", "Speakers (A)"]))
	speakers._speaker_picker.item_selected.emit(1)
	_expect(AudioDevices.speaker_choice == "Speakers (A)", "speakers chosen")

## R-23: the user comes back to the window, from a website for example.
func _look_again() -> void:
	_page.notification(Node.NOTIFICATION_APPLICATION_FOCUS_IN)

## R-32: the same settings as in the call, without what is on the page itself.
func _test_settings() -> void:
	var window: Control = _page._settings_window
	var button: Button = _page._settings_btn
	_expect(not window.visible, "the settings are closed at first")
	button.pressed.emit()
	await process_frame
	_expect(window.visible and window.tabs.keys() == ["qwen", "memory", "cohere",
		"kokoro", "silero", "tools", "advanced", "logs"], "the button opens them, a page for each model")
	for size in [Vector2i(760, 600), Vector2i(1280, 1360)]:
		root.size = size
		await process_frame
		await process_frame
		var box := window.get_global_rect()
		_expect(absf(box.get_center().x - size.x / 2.0) <= 1.0
			and box.position.y >= button.get_global_rect().end.y
			and box.end.y <= size.y, "in the middle of %s: %s" % [size, box])
	window.controls["tts/speed"].value = 1.2
	_expect(SettingsStore.load_settings(_root + "settings.json")["tts"]["speed"]
		== 1.2, "a change is stored for the call")
	var prompt: String = window.prompt_edit.text
	_page._avatar.select_avatar(0)
	_page._avatar.select_avatar(1)
	_expect(window.prompt_edit.text == prompt and not prompt.contains("Jane"),
		"another avatar leaves the prompt alone: %s" % prompt)
	window.controls["stt/device"].select(1)
	window.controls["stt/device"].item_selected.emit(1)
	_expect(_page._call._tts._stt["device"] == "cpu",
		"the backend hears of speech-to-text at once")
	button.pressed.emit()
	_expect(not window.visible, "the button closes them again")
	button.pressed.emit()
	var esc := InputEventKey.new()
	esc.keycode = KEY_ESCAPE
	esc.pressed = true
	window._unhandled_key_input(esc)
	_expect(not window.visible, "and so does Esc")

func _main_is_open() -> bool:
	return current_scene != null and current_scene.name == "Chat"

func _setup_is_open() -> bool:
	return current_scene != null and current_scene.name == "Setup"

func _idle() -> bool:
	return not _page._installer.busy

func _state(id: String) -> String:
	return _page._rows[id]["state"].text

func _hover(id: String) -> String:
	return _page._rows[id].tooltip_text

func _note(id: String) -> String:
	return _page._rows[id]["note"].text

func _button(id: String) -> Button:
	return _page._rows[id]["button"]

func _light(id: String) -> Color:
	return _page._rows[id]["light"].get_theme_stylebox("panel").bg_color

func _stub_up() -> bool:
	var tcp := StreamPeerTCP.new()
	tcp.connect_to_host("127.0.0.1", PORT)
	for i in 20:
		tcp.poll()
		if tcp.get_status() != StreamPeerTCP.STATUS_CONNECTING:
			break
		OS.delay_msec(10)
	return tcp.get_status() == StreamPeerTCP.STATUS_CONNECTED

func _size(file: String) -> int:
	return Requirements.file_size(_served + file)

func _sha(file: String) -> String:
	return FileAccess.get_sha256(_served + file)

func _bytes(path: String) -> PackedByteArray:
	return FileAccess.get_file_as_bytes(_root + path)

func _write(path: String, data: PackedByteArray) -> void:
	FileAccess.open(path, FileAccess.WRITE).store_buffer(data)

func _remove(path: String) -> void:
	if not DirAccess.dir_exists_absolute(path):
		return
	for sub in DirAccess.get_directories_at(path):
		_remove(path + "/" + sub)
	for file in DirAccess.get_files_at(path):
		DirAccess.remove_absolute(path + "/" + file)
	DirAccess.remove_absolute(path)

func _until(cond: Callable, what: String, timeout_ms := 20_000) -> void:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > timeout_ms:
			_expect(false, what + " (timeout)")
			return
		await process_frame
	_expect(true, what)

func _expect(ok: bool, what: String) -> void:
	print(("TEST OK (%s)" if ok else "TEST FAIL (%s)") % what)
	if not ok:
		_failures += 1
