extends SceneTree
# Headless smoke test for scenes/chat.tscn (R-2/R-16): loads the scene,
# verifies the default avatar instantiated and AvatarFraming produced a
# finite camera transform in front of the face, with either avatar.
# Run: Godot --headless --path . --script res://tests/godot/test_framing.gd

const ChatPage := preload("res://tests/godot/chat_page.gd")

var _main: Node
var _failures: int = 0

func _process(_delta: float) -> bool:
	root.size = Vector2i(960, 1080)   # a headless window starts tiny
	for avatar in ["man_v2", "woman_v2"]:
		_main = ChatPage.open(root, avatar)
		_main.set_open(_main.TRANSCRIPT, true)
		_main._on_transcript_dragged(960.0 - 560.0)   # little room (R-20)
		_main._do_reframe()
		_check_shot(avatar)
		if avatar == "woman_v2":
			_check_top_pin()
			_check_headless_rig(_main.get_node("Camera3D"))
		_main.free()
	if _failures > 0:
		print("TEST FAIL: %d problem(s)" % _failures)
		quit(1)
		return true
	print("TEST: framing OK")
	quit(0)
	return true

func _check_shot(label: String) -> void:
	var cam := _main.get_node_or_null("Camera3D") as Camera3D
	var avatar := _main.get_node_or_null("Avatar")
	if cam == null or avatar == null:
		print("TEST FAIL (%s): missing Camera3D or Avatar" % label)
		_failures += 1
		return
	var gp := cam.global_position
	# Avatars face +Z; camera must be on the +Z side looking back at -Z.
	var front := gp.z > 0.0
	var ok := is_finite(gp.x) and is_finite(gp.y) and is_finite(gp.z) and front
	var facing := -cam.global_basis.z  # camera forward
	print("TEST (%s): camera pos=%s forward=%s" % [label, gp, facing])
	# Head-and-shoulders close-up: camera forward must point back toward -Z
	# (at the avatar) and the camera must sit close to the head, near eye
	# height (a tight zoomed shot, not a low half-body one). The R-21
	# revision's taller preview box shrinks the visible band, so the
	# camera pulls back a little (distance guard 2.0 m).
	ok = ok and facing.z < -0.9 and gp.z < 2.0
	# Regression (user: top of head cut off): the camera must aim level at the
	# face, not tilted down. A downward tilt pushed the crown off the top of
	# the shot in the old framing.
	ok = ok and absf(facing.y) < 0.15
	var skel := _find_skeleton(avatar)
	if skel != null:
		var head_idx := skel.find_bone("Head")
		if head_idx >= 0:
			var head := skel.global_transform * skel.get_bone_global_pose(head_idx).origin
			var head_dist := gp.distance_to(head)
			print("TEST (%s): head_y=%.2f camera-to-head=%.2f" % [label, head.y, head_dist])
			# The width guard (R-20) keeps the whole body inside the visible
			# column, so the camera sits back; a single-avatar close-up lands
			# near 1-2 m.
			ok = ok and head_dist < 2.2 and head_dist > 0.4
			ok = ok and absf(gp.y - head.y) < 0.2
			# R-20: the head must project into the area the UI leaves visible.
			# The occlusion now comes from the real panel rects, so read
			# it off the camera instead of hard-coding sizes.
			var sp := cam.unproject_position(head)
			var vis := cam.get_viewport().get_visible_rect().size
			print("TEST (%s): head on screen at %s (vp %s)" % [label, sp, vis])
			var oc_l: float = cam.occluded_left_px
			var oc_r: float = cam.occluded_right_px
			var oc_t: float = cam.occluded_top_px
			var oc_b: float = cam.occluded_bottom_px
			print("TEST (%s): occluded left=%.0f right=%.0f top=%.0f bottom=%.0f" % [
				label, oc_l, oc_r, oc_t, oc_b])
			var col_center := oc_l + (vis.x - oc_l - oc_r) * 0.5
			ok = ok and oc_l == 0.0 and oc_r == 560.0 \
				and sp.x > oc_l and sp.y > oc_t \
				and sp.x < vis.x - oc_r and sp.y < vis.y - oc_b \
				and absf(sp.x - col_center) < vis.x * 0.15
	else:
		print("TEST FAIL (%s): no Skeleton3D under Avatar" % label)
		_failures += 1
	if not ok:
		print("TEST FAIL (%s): camera transform invalid" % label)
		_failures += 1


## R-21 revision (user: growing the window slid the avatar downwards): the
## top of the body must land a constant number of pixels below the top UI
## edge at every window height.
func _check_top_pin() -> void:
	var cam := _main.get_node_or_null("Camera3D") as AvatarFraming
	var avatar := _main.get_node_or_null("Avatar")
	var skel := _find_skeleton(avatar) if avatar != null else null
	if cam == null or skel == null:
		_failures += 1
		print("TEST FAIL (top pin): missing camera or skeleton")
		return
	var idx := skel.find_bone("HeadTop_End")
	if idx < 0:
		_failures += 1
		print("TEST FAIL (top pin): rig has no HeadTop_End bone")
		return
	var crown := skel.global_transform * skel.get_bone_global_pose(idx).origin
	var ys: Array[float] = []
	for sz in [Vector2i(1280, 720), Vector2i(1280, 1100), Vector2i(1280, 1440)]:
		root.size = sz
		_main._do_reframe()
		var p := cam.unproject_position(
			Vector3(crown.x, crown.y + cam.head_margin, crown.z))
		ys.append(p.y)
		print("TEST (top pin %dx%d): body top at screen y=%.1f (top UI edge %.0f)"
			% [sz.x, sz.y, p.y, cam.occluded_top_px])
	var spread: float = ys.max() - ys.min()
	if spread > 8.0 or ys[0] < cam.occluded_top_px:
		_failures += 1
		print(("TEST FAIL (top pin): the body top moved %.1f px across window "
			+ "heights (or sits behind the top bar)") % spread)

func _find_skeleton(root: Node) -> Skeleton3D:
	if root is Skeleton3D:
		return root as Skeleton3D
	for c in root.get_children():
		var f := _find_skeleton(c)
		if f != null:
			return f
	return null


## B-22: a skeleton with neither HeadTop_End nor Head must still give finite
## framing numbers (the top used to stay INF and the camera became NaN).
func _check_headless_rig(cam: Node) -> void:
	var avatar := Node3D.new()
	var skel := Skeleton3D.new()
	skel.add_bone("Hips")
	avatar.add_child(skel)
	root.add_child(avatar)
	var m: Dictionary = cam._measure(avatar)
	var ok := is_finite(float(m["top"])) and is_finite(float(m["bottom"])) 		and float(m["top"]) > float(m["bottom"])
	if ok:
		print("TEST OK (rig without head bones frames finitely): ", m)
	else:
		print("TEST FAIL (rig without head bones): ", m)
		_failures += 1
	avatar.free()
