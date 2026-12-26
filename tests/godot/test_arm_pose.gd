extends SceneTree
# Headless test for the arms-at-side pose (R-19): through the live chat.tscn,
# either avatar must have their arms rotated from the authored T-pose to
# hanging at the sides (arm chain direction close to straight down), after
# the page opens.
# Run: Godot --headless --path . --script res://tests/godot/test_arm_pose.gd

const ChatPage := preload("res://tests/godot/chat_page.gd")

var _main: Node
var _failures: int = 0

func _process(_delta: float) -> bool:
	for avatar in ["man_v2", "woman_v2"]:
		_main = ChatPage.open(root, avatar)
		_check(avatar)
		_main.free()
	if _failures > 0:
		print("TEST FAIL: %d problem(s)" % _failures)
		quit(1)
		return true
	print("TEST: arm pose OK")
	quit(0)
	return true

func _check(label: String) -> void:
	var avatar := _main.get_node_or_null("Avatar")
	var skel := _find_skeleton(avatar) if avatar != null else null
	if skel == null:
		print("TEST FAIL (%s): no Avatar/Skeleton3D" % label)
		_failures += 1
		return
	for side in ["Left", "Right"]:
		var upper := skel.find_bone(side + "UpperArm")
		var lower := skel.find_bone(side + "LowerArm")
		if upper < 0 or lower < 0:
			print("TEST FAIL (%s): %s arm bones missing" % [label, side])
			_failures += 1
			continue
		var pu: Vector3 = skel.get_bone_global_pose(upper).origin
		var pl: Vector3 = skel.get_bone_global_pose(lower).origin
		var dir := (pl - pu).normalized()
		# At the side = within ~17 deg of straight down (7 deg authored
		# outward + head-sway/breathing margin).
		var down_dot := dir.dot(Vector3.DOWN)
		print("TEST (%s): %s arm dir=%s dot(down)=%.3f" % [label, side, dir, down_dot])
		if down_dot < 0.95:
			print("TEST FAIL (%s): %s arm not lowered" % [label, side])
			_failures += 1

func _find_skeleton(node: Node) -> Skeleton3D:
	if node == null:
		return null
	if node is Skeleton3D:
		return node as Skeleton3D
	for c in node.get_children():
		var found := _find_skeleton(c)
		if found != null:
			return found
	return null
