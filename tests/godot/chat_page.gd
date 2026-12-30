extends RefCounted
## Opens the Chat page with the avatar chosen as on the Setup page, without
## services and without a settings file.

const CallOptions := preload("res://scripts/ui/call_options.gd")
const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")


static func open(root: Window, avatar := "man_v2") -> Node:
	CallOptions.camera_on = false   # the tests switch it on themselves
	var page: Node = load("res://scenes/chat.tscn").instantiate()
	var sup := page.get_node("Supervisor")   # R-15: tests never spawn services
	sup.start_backend = false
	sup.start_llama = false
	page._settings_panel = SettingsPanel.new("")
	page._settings_panel.settings["avatar"] = avatar
	root.add_child(page)
	return page
