extends RefCounted
## Selectable avatars (R-13/R-16) and how one is put on stage. Static only.

## The male and female VRM looks, both with the full Oculus 15-viseme set
## exposed as viseme_* morphs (the _v2 files were derived once from the
## original MetaPerson exports, which are no longer kept in the repo). They
## face the camera head-on (R-19); the T-pose arms are rotated down by the
## ArmPose node instead of yawing the rig out of shot. Both entries bind the
## same drivers - no per-avatar special casing. "voice" is the avatar's
## default Kokoro voice, used until the user picks one; "name" is what
## the avatar is called until the user changes it (R-16); "gender" (m/f, as in
## Kokoro's voice ids) limits which voices can be picked (R-16).
const AVATARS: Array[Dictionary] = [
	{"id": "man_v2", "label": "Male", "name": "John", "gender": "m", "path": "res://assets/man_v2.vrm",
		"origin": Vector3(0.0, 0.02, 0.0), "voice": "am_adam"},
	{"id": "woman_v2", "label": "Female", "name": "Jane", "gender": "f", "path": "res://assets/woman_v2.vrm",
		"origin": Vector3(0.0, 0.02, 0.0), "voice": "af_heart"},
]

const DEFAULT_AVATAR := 0


## AVATARS index for a stored avatar id; unknown/empty -> DEFAULT_AVATAR.
static func index_for(avatar_id: String) -> int:
	for i in AVATARS.size():
		if String(AVATARS[i]["id"]) == avatar_id:
			return i
	return DEFAULT_AVATAR


static func gender(index: int) -> String:
	return String(AVATARS[index]["gender"])


static func default_voice(index: int) -> String:
	return String(AVATARS[index]["voice"])


## "m" or "f", the second letter of a Kokoro voice id.
static func voice_gender(voice: String) -> String:
	return "m" if voice.substr(1, 1) == "m" else "f"


## Can the avatar speak with this voice: of its gender, and English. A voice
## reads by the rules of its own language, the first letter of its id (a =
## American, b = British), and the replies are English.
static func offers(index: int, voice: String) -> bool:
	return voice_gender(voice) == gender(index) and voice.left(1) in ["a", "b"]


## The voice the avatar speaks with: the picked one, or its own default when
## none is picked ("") or the picked one is not offered.
static func voice_for(index: int, picked: String) -> String:
	if not offers(index, picked):
		return default_voice(index)
	return picked


## Put AVATARS[index] under `host` as its child "Avatar".
static func instantiate(host: Node, index: int) -> void:
	var entry: Dictionary = AVATARS[index]
	var packed := load(String(entry["path"])) as PackedScene
	if packed == null:
		push_error("chat: cannot load avatar %s" % entry["path"])
		return
	var avatar := packed.instantiate() as Node3D
	if avatar == null:
		push_error("chat: %s did not instantiate a Node3D" % entry["path"])
		return
	avatar.name = "Avatar"
	avatar.transform = Transform3D(Basis.IDENTITY, entry["origin"] as Vector3)
	host.add_child(avatar)
