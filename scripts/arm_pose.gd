extends Node
## Arms-at-side rest pose (R-19). The VRM rigs rest in a T-pose (arms
## straight out to the sides), which is why the old framing yawned the
## avatar ~28 deg so the arms stayed out of shot (R-2). This node rotates
## both upper arms down instead, so the avatar can face the camera head-on
## with its arms hanging at its sides.
##
## The rotation comes from the rig itself, not hardcoded angles: for each
## UpperArm bone the authored UpperArm->LowerArm direction is rotated toward
## world-down, leaving `outward_deg` between the arm and vertical so the
## arms hang just clear of the torso. Applied as a world-space rotation
## around the bone pivot (the same parent-conjugation trick as IdleDriver's
## head sway), so it behaves the same whatever orientation the rig's bone
## frames have. The avatar is assumed upright (true for both VRM rigs).

const Log := preload("res://scripts/log.gd")

@export var avatar_path: NodePath = NodePath("../Avatar")
## Angle the lowered arm is held away from straight vertical (deg).
@export var outward_deg: float = 7.0

func _ready() -> void:
	var avatar := get_node_or_null(avatar_path)
	if avatar == null:
		push_error("ArmPose: avatar not found at %s" % avatar_path)
		return
	apply(avatar)

## Re-target at a new avatar (avatar picker, R-16).
func set_avatar(avatar: Node) -> void:
	apply(avatar)

## Rotate both arms down; returns {side: bone index or -1} for tests/logs.
func apply(avatar: Node) -> Dictionary:
	var skel := _find_skeleton(avatar)
	if skel == null:
		push_error("ArmPose: no Skeleton3D found under %s" % avatar.name)
		return {}
	var applied := {}
	for side in ["Left", "Right"]:
		applied[side] = _lower_arm(skel, side)
	Log.log("ArmPose[%s]: lowered bones L=%d R=%d (outward %.0f deg)" % [
		avatar.name, applied.get("Left", -1), applied.get("Right", -1),
		outward_deg])
	return applied

func _lower_arm(skel: Skeleton3D, side: String) -> int:
	var upper := skel.find_bone(side + "UpperArm")
	var lower := skel.find_bone(side + "LowerArm")
	if upper < 0 or lower < 0:
		push_warning("ArmPose: %sUpperArm/%sLowerArm bone missing" % [side, side])
		return -1
	# Authored (rest) arm direction in skeleton space.
	var pu: Vector3 = skel.get_bone_global_pose(upper).origin
	var pl: Vector3 = skel.get_bone_global_pose(lower).origin
	var dir := (pl - pu).normalized()
	# Desired direction: straight down, tilted `outward_deg` away from the
	# body (the arm's own horizontal side) so it clears the torso.
	var outward := Vector3(dir.x, 0.0, dir.z).normalized()
	if outward.length_squared() < 1e-9:
		outward = Vector3(dir.x, 0.0, 0.0)
	var o := deg_to_rad(outward_deg)
	var desired := (Vector3.DOWN * cos(o) + outward * sin(o)).normalized()
	var axis := dir.cross(desired)
	if axis.length_squared() < 1e-9:
		return upper  # arm already hangs where asked; nothing to rotate
	var world := Basis(axis.normalized(), dir.angle_to(desired))
	# Express the world-space rotation as a local pose rotation (same
	# conjugation as IdleDriver._apply_bone_sway) onto the authored pose.
	var parent := skel.get_bone_parent(upper)
	var ancestor: Basis = skel.get_bone_global_pose(parent).basis \
		if parent >= 0 else Basis.IDENTITY
	var base_rot := Basis(skel.get_bone_pose_rotation(upper))
	skel.set_bone_pose_rotation(upper,
		ancestor.inverse() * world * ancestor * base_rot)
	var nu: Vector3 = skel.get_bone_global_pose(upper).origin
	var nl: Vector3 = skel.get_bone_global_pose(lower).origin
	Log.log("ArmPose: %s arm dir %s -> %s" % [
		side, dir, (nl - nu).normalized()])
	return upper

func _find_skeleton(node: Node) -> Skeleton3D:
	if node is Skeleton3D:
		return node as Skeleton3D
	for c in node.get_children():
		var found := _find_skeleton(c)
		if found != null:
			return found
	return null
