extends "res://scripts/tts_client.gd"
# Test double (tests/godot/test_voice_ui.gd): the real client needs a live
# websocket on the hard-coded ws://127.0.0.1:8765 before send_voice_text()
# returns true. This stand-in reports every typed turn as sent and records
# it, so the typed-turn transcript behaviour (B-7/B-8) runs headless with
# no backend. cancel_turn() is recorded as well: the B-9 wiring under test
# is that stop_voice() (Stop pressed) and End call route through it,
# while its own send stays behind the connection check (a headless client
# is never connected, so nothing reaches a real WebSocketPeer). Everything
# else is inherited unchanged; swap it in with
# `tts.set_script(preload("res://tests/godot/mock_tts_client.gd"))`.
# NOTE: set_script() re-initialises the member variables.

var sent_turns: Array = []
var cancels := 0
var detaches := 0
var prepares := 0


func send_voice_text(text: String, image_b64: String = "") -> bool:
	sent_turns.append({"text": text, "image": image_b64})
	return true


func prepare_turn() -> void:
	prepares += 1


func cancel_turn() -> void:
	cancels += 1


func detach_image() -> void:
	detaches += 1
	clear_attachment()
