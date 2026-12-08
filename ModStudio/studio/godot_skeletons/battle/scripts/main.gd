extends Control
## The game's flow: title screen -> battles (following each battle's "next") -> end screen.
## In the auto-test every battle is played automatically, then the game quits with "MS_TEST: DONE".

const BattleScript := preload("res://scripts/battle.gd")

var _party_state: Array = []    # party entries carried between battles (HP kept unless heal_between_battles)


func _ready() -> void:
	if Game.data.is_empty():
		_message("The battle data could not be loaded.", "")
		if Game.autotest:
			get_tree().quit(1)
		return
	_party_state = Game.data.get("party", []).duplicate(true)
	if Game.autotest:
		Game.test_mark("TITLE")
		_start_battle(str(Game.data.get("start", "")))
	else:
		_title()


func _clear() -> void:
	for ch in get_children():
		ch.queue_free()


func _title() -> void:
	_clear()
	var bg := ColorRect.new()
	bg.color = Color(0.08, 0.08, 0.12)
	bg.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	add_child(bg)
	var box := VBoxContainer.new()
	box.set_anchors_preset(Control.PRESET_CENTER)
	box.alignment = BoxContainer.ALIGNMENT_CENTER
	box.add_theme_constant_override("separation", 18)
	add_child(box)
	var title := Label.new()
	title.text = str(Game.data.get("title", "Battle"))
	title.add_theme_font_size_override("font_size", 64)
	title.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	box.add_child(title)
	var sub := Label.new()
	sub.text = str(Game.data.get("subtitle", ""))
	sub.add_theme_font_size_override("font_size", 26)
	sub.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	box.add_child(sub)
	var start := Button.new()
	start.text = "Start"
	start.add_theme_font_size_override("font_size", 30)
	start.pressed.connect(func() -> void: _start_battle(str(Game.data.get("start", ""))))
	box.add_child(start)
	box.position -= box.get_combined_minimum_size() / 2
	start.grab_focus.call_deferred()


func _start_battle(id: String) -> void:
	if Game.battle(id).is_empty():
		Game.test_mark("FAIL no battle named '%s'" % id)
		_message("There is no battle named '%s' in battle.json." % id, "")
		if Game.autotest:
			get_tree().quit(1)
		return
	_clear()
	var b: Control = BattleScript.new()
	b.setup(id, _party_state)
	b.finished.connect(_on_finished.bind(id, b))
	add_child(b)


func _on_finished(result: String, id: String, b: Control) -> void:
	Game.results.append({"battle": id, "result": result})
	if not Game.data.get("heal_between_battles", true):
		for i in _party_state.size():
			_party_state[i]["hp"] = maxi(1, b.party[i].hp)
	var outcome: Dictionary = Game.battle(id).get(result, {})
	var next := str(outcome.get("next", ""))
	var text := str(outcome.get("text", "Victory!" if result == "victory" else "Defeat..."))
	if Game.autotest:
		if next != "" and result == "victory":
			_start_battle(next)
		else:
			Game.test_mark("DONE battles=%d last=%s" % [Game.results.size(), result])
			get_tree().quit(0)
		return
	_message(text, next if result == "victory" else "")


func _message(text: String, next: String) -> void:
	_clear()
	var bg := ColorRect.new()
	bg.color = Color(0.08, 0.08, 0.12)
	bg.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	add_child(bg)
	var box := VBoxContainer.new()
	box.position = Vector2(340, 260)
	box.custom_minimum_size = Vector2(600, 0)
	box.add_theme_constant_override("separation", 24)
	add_child(box)
	var l := Label.new()
	l.text = text
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	l.add_theme_font_size_override("font_size", 30)
	box.add_child(l)
	var btn := Button.new()
	btn.text = "Continue" if next != "" else "Back to title"
	btn.add_theme_font_size_override("font_size", 26)
	btn.pressed.connect(func() -> void:
		if next != "":
			_start_battle(next)
		else:
			_party_state = Game.data.get("party", []).duplicate(true)
			_title())
	box.add_child(btn)
	btn.grab_focus.call_deferred()
