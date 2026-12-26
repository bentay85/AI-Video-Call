extends RefCounted
## What the user chose on the Setup page for the call (R-28). For this run
## only, like the audio devices (audio_devices.gd): the next start is unmuted
## and without the camera again.

static var muted := false
static var camera_on := false
