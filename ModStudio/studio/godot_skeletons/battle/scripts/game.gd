extends Node
## Global game state (autoload "Game"). Reads res://data/battle.json, which holds the party, skills and battles.
## Mod Studio's auto-test runs the game with "-- --autotest": the battles play themselves fast and print
## "MS_TEST: ..." checkpoints that the studio reads to know the build works.

const DATA_PATH := "res://data/battle.json"

var data: Dictionary = {}
var autotest := false
var anim_scale := 1.0          # 0 in the auto-test: no waiting on animations
var results: Array = []        # [{"battle": id, "result": "victory"/"defeat"}] in the order they happened
var rng := RandomNumberGenerator.new()


func _ready() -> void:
	autotest = "--autotest" in OS.get_cmdline_user_args()
	if autotest:
		anim_scale = 0.0
		rng.seed = 12345            # the same fights every test run
		_watchdog.call_deferred()
	else:
		rng.randomize()
	load_data()


func load_data() -> void:
	var text := FileAccess.get_file_as_string(DATA_PATH)
	if text.is_empty():
		push_error("Game: cannot read %s" % DATA_PATH)
		test_mark("FAIL no battle data")
		return
	var parsed = JSON.parse_string(text)
	if typeof(parsed) != TYPE_DICTIONARY:
		push_error("Game: %s is not a JSON object" % DATA_PATH)
		test_mark("FAIL battle data is not valid JSON")
		return
	data = parsed
	test_mark("DATA_OK battles=%d" % data.get("battles", {}).size())


func skill(id: String) -> Dictionary:
	return data.get("skills", {}).get(id, {"name": id.capitalize(), "kind": "damage", "power": 1.0, "mp": 0, "target": "enemy"})


func battle(id: String) -> Dictionary:
	return data.get("battles", {}).get(id, {})


## Auto-test guard: stop at once if the main scene didn't load, and never run longer than a minute.
func _watchdog() -> void:
	await get_tree().process_frame
	var scene := get_tree().current_scene
	if scene == null or scene.get_script() == null:
		test_mark("FAIL the main scene or its script did not load (see the errors above)")
		get_tree().quit(1)
		return
	await get_tree().create_timer(60.0).timeout
	test_mark("FAIL the auto-test did not reach DONE within 60 seconds (stuck, or waiting for input?)")
	get_tree().quit(1)


## A checkpoint line for Mod Studio's auto-test (printed only when testing).
func test_mark(msg: String) -> void:
	if autotest:
		print("MS_TEST: " + msg)


## Wait for an animation beat; instant during the auto-test.
func wait(seconds: float) -> void:
	await get_tree().create_timer(seconds * anim_scale).timeout
