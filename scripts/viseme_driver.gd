class_name VisemeDriver
extends Node
## Phoneme-timed viseme lipsync (R-6).
##
## Two avatar profiles:
## - RPM15 (what chat.tscn uses, R-11/R-13): the man_v2/woman_v2 VRMs carry
##   the Oculus 15-viseme morphs as blend shapes named viseme_aa ...
##   viseme_nn (the Ready Player Me convention); those are bound by name.
##   Spans come from the segment "oculus" list.
## - VRM5 (any standard VRM without those morphs): the binding table comes
##   from the godot-vrm AnimationPlayer library - the VRM preset animations
##   (aa/ih/ou/ee/oh) contain blend-shape tracks that identify which mesh
##   morph targets implement each viseme and at what weight. Spans come
##   from the segment "visemes" list. Kept so a plain VRM avatar dropped
##   into AVATARS still lipsyncs.
##
## During playback the driver samples the segment viseme timelines received
## from TtsClient at the audio stream position and drives the blend-shape
## values with attack/release smoothing.

signal viseme_changed(viseme: String, weight: float)  # debug aid

@export var avatar_path: NodePath = NodePath("../Avatar")
@export var tts_path: NodePath = NodePath("../Tts")
enum Profile { VRM5, RPM15 }
@export var profile: Profile = Profile.VRM5
## Exponential smoothing time constants for mouth opening / closing.
@export var attack_sec: float = 0.02
@export var release_sec: float = 0.06
## The others let go this fast when the lips must meet: at 0.06 s they still
## held the mouth open when the p, b or m was heard.
@export var closing_release_sec: float = 0.02

const Log := preload("res://scripts/log.gd")

const VISEMES: PackedStringArray = ["aa", "ih", "ou", "ee", "oh"]
## RPM/Oculus 15-set mouth visemes (sil = all-zero neutral, no blendshape).
const VISEMES_RPM15: PackedStringArray = [
	"aa", "E", "I", "O", "U", "PP", "FF", "TH", "DD", "kk", "CH", "SS", "nn", "RR",
]
const RPM_BLEND_PREFIX := "viseme_"
## p, b, m and f, v
const CLOSING: PackedStringArray = ["PP", "FF"]

var _viseme_names: PackedStringArray
var _spans_key: String      # segment field carrying this profile's spans
var _bindings: Dictionary = {}   # viseme -> Array[{mesh, index, weight}]
var _weights: Dictionary = {}    # viseme -> current 0..1
var _segments: Array = []        # segment dicts from TtsClient (+start_time)
var _tts: Node

func _ready() -> void:
	_tts = get_node_or_null(tts_path)
	if _tts == null:
		push_error("VisemeDriver: TtsClient not found at %s" % tts_path)
		return
	if profile == Profile.RPM15:
		_viseme_names = VISEMES_RPM15
		_spans_key = "oculus"
	else:
		_viseme_names = VISEMES
		_spans_key = "visemes"
	for v in _viseme_names:
		_weights[v] = 0.0
	set_avatar(get_node_or_null(avatar_path))
	_tts.segment_received.connect(_on_segment)
	# Left in the list, a long reply's last segments moved the mouth at the
	# same position of the next reply, past its end too.
	_tts.stream_reset.connect(func() -> void: _segments.clear())

## Re-target the driver at a different avatar (avatar picker, R-16): drops
## the old bindings and any segment timeline that belonged to the old rig.
func set_avatar(avatar: Node) -> void:
	_bindings = {}
	_segments.clear()
	if avatar == null:
		push_error("VisemeDriver: avatar not found at %s" % avatar_path)
		return
	if profile == Profile.RPM15:
		_build_named_blendshape_bindings(avatar)
	else:
		_build_vrm_preset_bindings(avatar)
	var counts := {}
	for v in _bindings:
		counts[v] = (_bindings[v] as Array).size()
	Log.log("VisemeDriver[%s]: bindings: %s" % [Profile.keys()[profile], counts])

func _process(delta: float) -> void:
	var pos: float = _tts.get_stream_position()
	_prune_segments(pos)
	var targets := sample_targets(_segments, pos, _viseme_names, _spans_key)
	var release := release_sec
	for v in CLOSING:
		if targets.get(v, 0.0) > 0.0:
			release = closing_release_sec
	for v in _viseme_names:
		var target: float = targets.get(v, 0.0)
		var tau: float = attack_sec if target > _weights[v] else release
		var next: float = lerpf(_weights[v], target, 1.0 - exp(-delta / tau))
		if absf(next - _weights[v]) < 0.001 and target == 0.0 and next < 0.001:
			next = 0.0
		if next != _weights[v]:
			viseme_changed.emit(v, next)
		_weights[v] = next
		_apply(v, next)

## Pure timeline sampling: weight 1.0 for the viseme span covering `pos`,
## 0.0 elsewhere ("sil" spans and gaps leave everything at zero).
static func sample_targets(
	segments: Array, pos: float,
	visemes: PackedStringArray, spans_key: String
) -> Dictionary:
	var out := {}
	for v in visemes:
		out[v] = 0.0
	for seg in segments:
		var rel := pos - float(seg["start_time"])
		if rel < 0.0:
			continue  # segment not reached yet
		for span in seg.get(spans_key, []):
			if rel < float(span["t0"]):
				break  # spans are sorted within a segment
			if rel < float(span["t1"]):
				var v := String(span["v"])
				if out.has(v):
					for other in visemes:
						out[other] = 0.0
					out[v] = 1.0
				break
	return out

func _on_segment(segment: Dictionary) -> void:
	_segments.append(segment)

func _prune_segments(pos: float) -> void:
	while not _segments.is_empty():
		var seg: Dictionary = _segments[0]
		var seg_end: float = float(seg["start_time"]) + float(seg.get("duration", 0.0))
		if seg_end < pos - 0.5:
			_segments.remove_at(0)
		else:
			break

## RPM15: bind every mesh morph target named "viseme_<id>" under the avatar
## (Ready Player Me / Oculus naming). One viseme may live on several meshes
## (head, teeth): bind all of them so the whole mouth region moves together.
func _build_named_blendshape_bindings(avatar: Node) -> void:
	for mesh in _collect_mesh_instances(avatar):
		if mesh.mesh == null:
			continue
		for i in mesh.mesh.get_blend_shape_count():
			var bs_name := String(mesh.mesh.get_blend_shape_name(i))
			if not bs_name.begins_with(RPM_BLEND_PREFIX):
				continue
			var v := bs_name.substr(RPM_BLEND_PREFIX.length())
			if not _weights.has(v):
				continue  # viseme_sil and anything outside the driven set
			if not _bindings.has(v):
				_bindings[v] = []
			_bindings[v].append({"mesh": mesh, "index": i, "weight": 1.0})

static func _collect_mesh_instances(node: Node) -> Array[MeshInstance3D]:
	var out: Array[MeshInstance3D] = []
	if node is MeshInstance3D:
		out.append(node as MeshInstance3D)
	for c in node.get_children():
		out.append_array(_collect_mesh_instances(c))
	return out

## VRM5: extract bindings from the godot-vrm preset animations.
func _build_vrm_preset_bindings(avatar: Node) -> void:
	var anim_player := _find_animation_player(avatar)
	if anim_player == null:
		push_error("VisemeDriver: no AnimationPlayer under %s" % avatar_path)
		return
	for v in _viseme_names:
		if not anim_player.has_animation(v):
			push_warning("VisemeDriver: avatar has no '%s' animation" % v)
			continue
		var anim := anim_player.get_animation(v)
		var bound := extract_blendshape_bindings(anim, anim_player)
		_bindings[v] = bound
		if bound.is_empty():
			push_warning("VisemeDriver: animation '%s' has no blend-shape tracks" % v)

## Reads every blend-shape track of a VRM preset animation and returns
## [{mesh, index, weight}] entries identifying the morph targets (mesh,
## morph index, target weight) that implement the viseme. Static so tests
## can call it without a live scene. godot-vrm writes the preset tracks
## with paths relative to the AnimationPlayer's parent.
static func extract_blendshape_bindings(anim: Animation, anim_player: AnimationPlayer) -> Array:
	var bound: Array = []
	for t in anim.get_track_count():
		if anim.track_get_type(t) != Animation.TYPE_BLEND_SHAPE:
			continue
		# Canonical blend-shape track path: "Node/Path:blendshape_name".
		var raw := str(anim.track_get_path(t))
		var node_part := raw.get_slice(":", 0)
		var mesh := anim_player.get_node_or_null(node_part) as MeshInstance3D
		if mesh == null:
			var parent := anim_player.get_parent()
			if parent != null:
				mesh = parent.get_node_or_null(node_part) as MeshInstance3D
		if mesh == null or mesh.mesh == null:
			push_warning("VisemeDriver: bad mesh in %s track" % raw)
			continue
		var bs_name := raw.get_slice(":", 1)
		var idx := -1
		for i in mesh.mesh.get_blend_shape_count():
			if mesh.mesh.get_blend_shape_name(i) == bs_name:
				idx = i
				break
		if idx < 0:
			push_warning("VisemeDriver: blendshape '%s' missing on %s" % [bs_name, mesh.name])
			continue
		bound.append({"mesh": mesh, "index": idx, "weight": anim.track_get_key_value(t, 0)})
	return bound

## Diagnostics/test hook: viseme -> number of bound blend shapes.
func get_binding_counts() -> Dictionary:
	var out := {}
	for v in _bindings:
		out[v] = (_bindings[v] as Array).size()
	return out

func _apply(viseme: String, value: float) -> void:
	for b in _bindings.get(viseme, []):
		b["mesh"].set_blend_shape_value(b["index"], value * float(b["weight"]))

func _find_animation_player(node: Node) -> AnimationPlayer:
	if node is AnimationPlayer:
		return node as AnimationPlayer
	for c in node.get_children():
		var found := _find_animation_player(c)
		if found != null:
			return found
	return null
