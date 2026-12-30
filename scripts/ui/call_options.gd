extends RefCounted
## What the user chose on the Setup page for the call (R-28). For this run
## only: the next start is unmuted and with the camera again.

static var muted := false
## Wanted; it is on where there is one too, see shows_camera().
static var camera_on := true
## Is any camera connected? Taken to be so until the backend has listed them.
static var has_camera := true


static func shows_camera() -> bool:
	return camera_on and has_camera
