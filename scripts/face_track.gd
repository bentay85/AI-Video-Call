class_name FaceTrack
extends RefCounted
## The face movement that belongs to the audio on the stream (R-7): frames
## from the backend's "face" messages, read at the playback position.

## Consecutive frames: {start, fps, weights: Array[PackedFloat32Array],
## head: Array[Vector3]}. One per utterance.
var _runs: Array[Dictionary] = []
## The blend shapes the weights belong to, in their order.
var names: PackedStringArray = []

func clear() -> void:
	_runs.clear()

## `message` with "start_time": where its first frame is on the stream.
func add(message: Dictionary) -> void:
	names = PackedStringArray(message["names"])
	var start: float = message["start_time"]
	var fps: float = message["fps"]
	var run: Dictionary = {} if _runs.is_empty() else _runs[-1]
	if run.is_empty() or absf(_end(run) + 1.0 / fps - start) > 0.5 / fps:
		_runs = _runs.filter(func(r: Dictionary) -> bool:
			return _end(r) > start - 60.0)
		run = {"start": start, "fps": fps, "weights": [], "head": []}
		_runs.append(run)
	for w: Array in message["weights"]:
		run["weights"].append(PackedFloat32Array(w))
	for h: Array in message["head"]:
		run["head"].append(Vector3(h[0], h[1], h[2]))

## {weights, head} at `pos`, between the two nearest frames; {} where the
## backend sent nothing (not speaking, or not there yet).
func sample(pos: float) -> Dictionary:
	for run in _runs:
		var weights: Array = run["weights"]
		var at: float = (pos - run["start"]) * run["fps"]
		if weights.is_empty() or at < -1.0 or at > weights.size():
			continue
		at = clampf(at, 0.0, weights.size() - 1.0)
		var i := int(at)
		var j := mini(i + 1, weights.size() - 1)
		var out: PackedFloat32Array = weights[i].duplicate()
		for k in out.size():
			out[k] = lerpf(out[k], weights[j][k], at - i)
		return {"weights": out,
			"head": (run["head"][i] as Vector3).lerp(run["head"][j], at - i)}
	return {}

func _end(run: Dictionary) -> float:
	return run["start"] + (run["weights"].size() - 1) / float(run["fps"])
