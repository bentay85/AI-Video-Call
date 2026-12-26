class_name AvatarFraming
extends Camera3D
## Frames the VRM avatar in a front, centered head-and-shoulders close-up (R-2).
##
## The camera sits on the side the avatar faces (avatar_facing), looking
## straight back at the subject at the frame's vertical center. The vertical
## span kept in frame is top-of-head down to just below the shoulders, so the
## face and shoulders fill a portrait shot and the wide T-pose arms (which the
## VRM rig rests in) fall outside the narrow horizontal view.
##
## Heights come from the skeleton's HeadTop_End and shoulder bones so the
## framing adapts to any avatar height; it does not assume a specific model.
##
## NOTE: with this godot-vrm version the imported VRM avatars end up facing +Z
## (its -Z side shows the back), so avatar_facing defaults to +Z. Flip it to
## -Z if a future importer version rotates the avatar.

const Log := preload("res://scripts/log.gd")

@export var avatar_path: NodePath = NodePath("../Avatar")
## World-space direction the avatar's face points; the camera is placed on
## that side of the head.
@export var avatar_facing: Vector3 = Vector3(0, 0, 1)
## Bone whose height defines the top of the frame (above the hairline).
@export var top_bone: StringName = &"HeadTop_End"
## Bone whose height the top-of-frame margin is measured from if `top_bone`
## is missing from the rig (a fallback only: the Head bone is below the crown).
@export var head_bone: StringName = &"Head"
## Bone whose height defines the bottom of the frame (the shoulder line).
@export var bottom_bone: StringName = &"Neck"
## World-space margin kept above the top bone.
@export var head_margin: float = 0.06
## World-space of chest kept below the bottom (shoulder) bone.
@export var chest_margin: float = 0.14
## Fallback top-to-bottom distance if the rig lacks the bones.
@export var default_spine_length: float = 0.45
## Fraction of the vertical view the body occupies (1.0 = body fills frame).
@export var frame_fill: float = 0.90
## Viewport pixels covered by UI at the left / right / top / bottom edges
## (R-20: the settings panel on the left, the conversation panel
## on the right, the button bar at the bottom). The shot is shifted (h_offset/v_offset) so the avatar is
## never behind UI text, and pulled back if the body would be wider than
## the visible column.
@export var occluded_left_px: float = 0.0
@export var occluded_right_px: float = 0.0
@export var occluded_top_px: float = 0.0
@export var occluded_bottom_px: float = 0.0
## Pixels kept between the top of the body and the bottom of the top UI
## edge (R-21 revision): the body TOP is the vertical anchor, at a constant
## distance from the top of the window at every window height. The shot is
## no longer vertically centered - growing the window used to slide the
## avatar downwards (user report).
@export var top_anchor_px: float = 24.0
## Bone pair used to measure the body's horizontal spread for the width guard
## (shoulders do not move when ArmPose lowers the arms, so they are stable).
@export var left_shoulder_bone: StringName = &"LeftShoulder"
@export var right_shoulder_bone: StringName = &"RightShoulder"
## Fallback shoulder bones if the rig lacks the shoulder joints.
@export var left_arm_bone: StringName = &"LeftUpperArm"
@export var right_arm_bone: StringName = &"RightUpperArm"
## Extra world-space width kept on each side of the body (clears the lowered
## arms / hair so they do not touch the panels).
@export var width_margin: float = 0.06

func _ready() -> void:
	reframe()

## Recompute and apply the shot. Called at startup and whenever the avatar
## is swapped (avatar picker, R-16); re-resolves avatar_path each time.
func reframe() -> void:
	var primary := get_node_or_null(avatar_path) as Node3D
	if primary == null:
		push_error("AvatarFraming: no Node3D at %s" % avatar_path)
		return
	var m := _measure(primary)
	var top := float(m["top"])
	var bottom := float(m["bottom"])
	var max_half_width := float(m["half_width"])
	var aim := m["head"] as Vector3

	# Vertical FOV drives distance: frame_height is the world height the camera
	# sees top-to-bottom; frame_fill lets the body fill a set fraction of it.
	var frame_height := (top - bottom) / frame_fill
	var aspect := _viewport_aspect()
	var vp_size := _viewport_size()
	if occluded_top_px > 0.0 or occluded_bottom_px > 0.0:
		# The body must fill frame_fill of the *visible* height, not of the
		# whole viewport (the HUD strip on top and the preview box at the
		# bottom cover part of it).
		var visible_y: float = vp_size.y - occluded_top_px - occluded_bottom_px
		if visible_y > 100.0:
			frame_height *= vp_size.y / visible_y
	# Width guard (R-20): the body's horizontal spread (shoulders + margin)
	# must fit inside the visible column left over between the left and right
	# panels, so no part of the avatar - and none of the panel text - overlaps
	# the other. Pull the camera back (grow the frame) when it would not fit.
	if max_half_width > 0.0 and (occluded_left_px > 0.0 or occluded_right_px > 0.0) \
			and vp_size.x > occluded_left_px + occluded_right_px + 100.0:
		var col_px: float = vp_size.x - occluded_left_px - occluded_right_px
		var col_fraction: float = col_px / vp_size.x
		var body_width: float = 2.0 * max_half_width + 2.0 * width_margin
		var frame_width: float = frame_height * aspect
		if body_width > frame_width * col_fraction:
			var grown: float = body_width / (col_fraction * aspect)
			Log.log(("AvatarFraming: body %.2fm wider than the %.0fpx visible "
				+ "column; widening frame height %.2f -> %.2f")
				% [body_width, col_px, frame_height, grown])
			frame_height = grown
	var distance: float = frame_height / (2.0 * tan(deg_to_rad(fov) * 0.5))

	# Place the camera on the side the avatar faces, at the frame's vertical
	# center, and look straight ahead (no tilt): a tilt aimed the old framing
	# below the eyes and clipped the crown off the top of the shot.
	var facing := avatar_facing.normalized()
	var center_y := (top + bottom) * 0.5
	global_position = Vector3(aim.x, center_y, aim.z) + facing * distance
	look_at(Vector3(aim.x, center_y, aim.z), Vector3.UP)
	_recenter_for_ui(Vector3(aim.x, center_y, aim.z), top)
	Log.log("AvatarFraming: %s top=%.2f bottom=%.2f dist=%.2f cam=%s" % [
		primary.name, top, bottom, distance, str(global_position)])

## Shift the frustum (h_offset/v_offset) so the shot stays clear of the UI
## (R-20): horizontally the shot's center goes to the middle of the area the
## panels leave visible; vertically the BODY TOP is anchored `top_anchor_px`
## below the top UI edge at every window height (R-21 revision - centering
## the shot slid the avatar down as the window grew). The offset->screen-
## shift mapping is solved by sampling (two unprojected points), which stays
## exact whatever the projection math does with the offsets.
func _recenter_for_ui(center: Vector3, body_top: float) -> void:
	h_offset = 0.0
	v_offset = 0.0
	if occluded_left_px <= 0.0 and occluded_right_px <= 0.0 \
			and occluded_top_px <= 0.0 and occluded_bottom_px <= 0.0:
		return
	var vp := get_viewport()
	if vp == null:
		return
	var size := vp.get_visible_rect().size
	if size.x <= occluded_left_px + occluded_right_px + 100.0 \
			or size.y <= occluded_top_px + occluded_bottom_px + 100.0:
		push_warning(("AvatarFraming: viewport too small for the UI occlusion "
			+ "(%s, left=%.0f right=%.0f top=%.0f bottom=%.0f); "
			+ "leaving the shot centered")
			% [size, occluded_left_px, occluded_right_px, occluded_top_px,
				occluded_bottom_px])
		return
	if occluded_left_px > 0.0 or occluded_right_px > 0.0:
		var p0 := unproject_position(center)
		h_offset = 0.25
		var p1 := unproject_position(center)
		if absf(p1.x - p0.x) > 0.01:
			h_offset = clampf(
				(occluded_left_px
					+ (size.x - occluded_left_px - occluded_right_px) * 0.5
					- p0.x) / (p1.x - p0.x) * 0.25, -1.0, 1.0)
	if occluded_top_px > 0.0 or occluded_bottom_px > 0.0:
		# The top of the body (crown + margin), not the shot center: it must
		# land a constant number of pixels below the top UI edge.
		var top_point := Vector3(center.x, body_top, center.z)
		var q0 := unproject_position(top_point)
		v_offset = 0.25
		var q1 := unproject_position(top_point)
		if absf(q1.y - q0.y) > 0.01:
			v_offset = clampf(
				(occluded_top_px + top_anchor_px - q0.y) / (q1.y - q0.y)
					* 0.25, -1.0, 1.0)
	Log.log(("AvatarFraming: UI shift h_offset=%.3f v_offset=%.3f "
		+ "(occluded left=%.0f right=%.0f top=%.0f bottom=%.0f)")
		% [h_offset, v_offset, occluded_left_px, occluded_right_px,
			occluded_top_px, occluded_bottom_px])

## Vertical span and head position for one avatar, from its skeleton bones.
func _measure(avatar: Node3D) -> Dictionary:
	var skeleton := _find_skeleton(avatar)
	if skeleton == null:
		push_error("AvatarFraming: no Skeleton3D found under %s" % avatar.name)
		var base := avatar.global_position
		return {
			"top": base.y + default_spine_length,
			"bottom": base.y,
			"head": Vector3(base.x, 0.0, base.z),
		}

	var top_pos := _bone_world_position(skeleton, top_bone)
	if top_pos.y == INF:  # rig has no crown bone; fall back to Head + margin
		top_pos = _bone_world_position(skeleton, head_bone)
		top_pos.y += head_margin
	if top_pos.y == INF:
		# B-22: neither crown nor head bone - an INF top made the camera
		# transform inf/NaN. Frame a default span above the skeleton root.
		push_warning(("AvatarFraming: no %s/%s bone on %s; framing a default "
			+ "span above the skeleton") % [top_bone, head_bone, skeleton.name])
		top_pos = skeleton.global_position
		top_pos.y += default_spine_length
	var bottom_pos := _bone_world_position(skeleton, bottom_bone)

	var top := top_pos.y + head_margin
	var bottom := bottom_pos.y - chest_margin
	if bottom_pos.y == INF or bottom >= top:
		# Missing shoulder bone (or bad rig): keep a fixed head-to-chest span.
		bottom = top - default_spine_length
	return {"top": top, "bottom": bottom, "head": Vector3(top_pos.x, 0.0, top_pos.z),
		"half_width": _shoulder_half_width(skeleton)}

## Half the body's horizontal spread (world units), used by the width guard.
## Measured from the shoulder joints (stable) and, if the rig lacks them, from
## the upper-arm pivots. The avatar faces +Z, so the screen x axis is world x.
func _shoulder_half_width(skel: Skeleton3D) -> float:
	var a := _bone_world_position(skel, left_shoulder_bone)
	var b := _bone_world_position(skel, right_shoulder_bone)
	if a.y == INF or b.y == INF:
		a = _bone_world_position(skel, left_arm_bone)
		b = _bone_world_position(skel, right_arm_bone)
	if a.y == INF or b.y == INF:
		push_warning(("AvatarFraming: no shoulder/upper-arm bones on %s; "
			+ "width guard disabled for this rig") % skel.name)
		return 0.0
	return absf(a.x - b.x) * 0.5

## Viewport width/height ratio; portrait 0.75 fallback outside a window.
func _viewport_aspect() -> float:
	var size := _viewport_size()
	if size.y <= 0.0:
		return 0.75
	return size.x / size.y

## Viewport size in pixels; a portrait fallback outside a window.
func _viewport_size() -> Vector2:
	var vp := get_viewport()
	if vp == null:
		return Vector2(720.0, 960.0)
	return vp.get_visible_rect().size

func _find_skeleton(root: Node) -> Skeleton3D:
	if root is Skeleton3D:
		return root as Skeleton3D
	for child in root.get_children():
		var found := _find_skeleton(child)
		if found != null:
			return found
	return null

## World-space position of a bone; returns (x, INF, z) sentinel when missing.
func _bone_world_position(skel: Skeleton3D, bone: StringName) -> Vector3:
	var idx := skel.find_bone(String(bone))
	if idx < 0:
		push_warning("AvatarFraming: bone '%s' not found on %s" % [bone, skel.name])
		return Vector3(skel.global_position.x, INF, skel.global_position.z)
	return skel.global_transform * skel.get_bone_global_pose(idx).origin
