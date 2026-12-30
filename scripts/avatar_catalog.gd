extends RefCounted
## Selectable avatars (R-13/R-16) and how one is put on stage. Static only.

## The male and female VRM looks, both with the full Oculus 15-viseme set
## exposed as viseme_* morphs (the _v2 files were derived once from the
## original MetaPerson exports, which are no longer kept in the repo). They
## face the camera head-on (R-19); the T-pose arms are rotated down by the
## ArmPose node instead of yawing the rig out of shot. Both entries bind the
## same drivers - no per-avatar special casing. "voice" is the avatar's
## default English Kokoro voice, used until the user picks one; "name" is what
## the avatar is called until the user changes it (R-16); "gender" (m/f, as in
## Kokoro's voice ids) limits which voices can be picked (R-16).
const AVATARS: Array[Dictionary] = [
	{"id": "man_v2", "label": "Male", "name": "John", "gender": "m", "path": "res://assets/man_v2.vrm",
		"origin": Vector3(0.0, 0.02, 0.0), "voice": "am_adam"},
	{"id": "woman_v2", "label": "Female", "name": "Jane", "gender": "f", "path": "res://assets/woman_v2.vrm",
		"origin": Vector3(0.0, 0.02, 0.0), "voice": "af_heart"},
]

const Languages := preload("res://scripts/ui/languages.gd")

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


## The voices for the other languages, when the avatar is set to one (R-33), until
## the user picks one: his, hers.
## French has a female voice only, which he then speaks with, too.
const VOICES := {
	"zh": ["zm_yunxi", "zf_xiaoxiao"],
	"ja": ["jm_kumo", "jf_alpha"],
	"es": ["em_alex", "ef_dora"],
	"fr": ["ff_siwis", "ff_siwis"],
	"it": ["im_nicola", "if_sara"],
	"pt": ["pm_alex", "pf_dora"],
	"hi": ["hm_omega", "hf_alpha"],
}


## Can the avatar speak with this voice: of its gender, and one of the language
## it is set to, so that it has no accent; "" = Automatic, any language.
static func offers(index: int, voice: String, language: String) -> bool:
	return Languages.speaks(language, voice) \
		and (voice_gender(voice) == gender(index)
			or Languages.speaks("fr", voice))


## The voice the avatar speaks with: the picked one, or its own default when
## none is picked ("") or the picked one is not offered.
static func voice_for(index: int, picked: String, language: String) -> String:
	if offers(index, picked, language):
		return picked
	if VOICES.has(language):
		return VOICES[language]["mf".find(gender(index))]
	return default_voice(index)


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
