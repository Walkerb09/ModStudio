extends Control
## A turn-based battle screen. Built in code so the whole battle lives in this one script and battle.json.
## Turn order is by speed. On a party member's turn the player picks a skill, then a target. Enemies pick at random.
## Emits `finished("victory")` or `finished("defeat")`.

signal finished(result: String)

var battle_id := ""
var party: Array[Combatant] = []
var enemies: Array[Combatant] = []
var turn := 0

var _log: Label
var _menu: VBoxContainer
var _party_box: VBoxContainer
var _enemy_box: HBoxContainer
var _views := {}             # Combatant -> {"panel": Control, "bar": ProgressBar, "label": Label}
var _choice: Array = []      # filled by the menu: [skill_id, target or null]
var _picked := false


func setup(id: String, party_data: Array) -> void:
	battle_id = id
	var b := Game.battle(id)
	for d in party_data:
		party.append(Combatant.from_dict(d, false))
	for d in b.get("enemies", []):
		enemies.append(Combatant.from_dict(d, true))


func _ready() -> void:
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	var b := Game.battle(battle_id)
	var bg := ColorRect.new()
	bg.color = Color.from_string(str(b.get("bg_color", "#202030")), Color(0.12, 0.12, 0.18))
	bg.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	add_child(bg)
	var bg_path := str(b.get("background", ""))
	if bg_path != "" and ResourceLoader.exists(bg_path):
		var tex := TextureRect.new()
		tex.texture = load(bg_path)
		tex.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
		tex.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
		tex.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_COVERED
		add_child(tex)

	_enemy_box = HBoxContainer.new()
	_enemy_box.alignment = BoxContainer.ALIGNMENT_CENTER
	_enemy_box.add_theme_constant_override("separation", 40)
	_enemy_box.position = Vector2(0, 60)
	_enemy_box.size = Vector2(1280, 300)
	add_child(_enemy_box)
	for e in enemies:
		_enemy_box.add_child(_make_view(e, Vector2(180, 180)))

	var bottom := HBoxContainer.new()
	bottom.position = Vector2(20, 420)
	bottom.size = Vector2(1240, 280)
	bottom.add_theme_constant_override("separation", 20)
	add_child(bottom)
	_party_box = VBoxContainer.new()
	_party_box.custom_minimum_size = Vector2(420, 0)
	bottom.add_child(_party_box)
	for p in party:
		_party_box.add_child(_make_view(p, Vector2(64, 64)))
	_menu = VBoxContainer.new()
	_menu.custom_minimum_size = Vector2(260, 0)
	bottom.add_child(_menu)
	_log = Label.new()
	_log.custom_minimum_size = Vector2(520, 0)
	_log.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_log.add_theme_font_size_override("font_size", 22)
	bottom.add_child(_log)

	Game.test_mark("BATTLE_START %s party=%d enemies=%d" % [battle_id, party.size(), enemies.size()])
	_say(str(b.get("intro", "Enemies appear!")))
	_run.call_deferred()


func _make_view(c: Combatant, pic_size: Vector2) -> Control:
	var box: BoxContainer = VBoxContainer.new() if c.is_enemy else HBoxContainer.new()
	box.alignment = BoxContainer.ALIGNMENT_CENTER
	box.add_theme_constant_override("separation", 10)
	var pic: Control
	if c.sprite != "" and ResourceLoader.exists(c.sprite):
		var t := TextureRect.new()
		t.texture = load(c.sprite)
		t.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
		t.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
		pic = t
	else:
		var r := ColorRect.new()
		r.color = c.color
		pic = r
	pic.custom_minimum_size = pic_size
	box.add_child(pic)
	var info := VBoxContainer.new()
	var label := Label.new()
	label.add_theme_font_size_override("font_size", 20)
	info.add_child(label)
	var bar := ProgressBar.new()
	bar.custom_minimum_size = Vector2(170, 14)
	bar.show_percentage = false
	bar.max_value = c.max_hp
	var fill := StyleBoxFlat.new()
	fill.bg_color = Color("#d9534f") if c.is_enemy else Color("#5cb85c")
	fill.set_corner_radius_all(4)
	bar.add_theme_stylebox_override("fill", fill)
	var back := StyleBoxFlat.new()
	back.bg_color = Color(0, 0, 0, 0.5)
	back.set_corner_radius_all(4)
	bar.add_theme_stylebox_override("background", back)
	info.add_child(bar)
	box.add_child(info)
	_views[c] = {"panel": box, "bar": bar, "label": label, "pic": pic}
	_refresh(c)
	return box


func _refresh(c: Combatant) -> void:
	var v: Dictionary = _views[c]
	(v["bar"] as ProgressBar).value = c.hp
	var text := "%s  HP %d/%d" % [c.name, c.hp, c.max_hp]
	if not c.is_enemy and c.max_mp > 0:
		text += "  MP %d/%d" % [c.mp, c.max_mp]
	(v["label"] as Label).text = text
	(v["panel"] as Control).modulate = Color(1, 1, 1, 1.0 if c.alive() else 0.35)


func _say(text: String) -> void:
	_log.text = text
	if Game.autotest:
		print("  [battle] " + text)


func _living(list: Array[Combatant]) -> Array[Combatant]:
	var out: Array[Combatant] = []
	for c in list:
		if c.alive():
			out.append(c)
	return out


func _run() -> void:
	await Game.wait(1.0)
	while true:
		turn += 1
		if turn > 200:
			Game.test_mark("FAIL battle %s did not end after 200 turns" % battle_id)
			finished.emit("defeat")
			return
		var order: Array[Combatant] = _living(party) + _living(enemies)
		order.sort_custom(func(a: Combatant, b: Combatant) -> bool: return a.spd > b.spd)
		for actor in order:
			if not actor.alive():
				continue
			if actor.is_enemy:
				await _enemy_turn(actor)
			else:
				await _party_turn(actor)
			var result := _outcome()
			if result != "":
				Game.test_mark("%s %s turns=%d" % [result.to_upper(), battle_id, turn])
				await Game.wait(1.2)
				finished.emit(result)
				return


func _outcome() -> String:
	if _living(enemies).is_empty():
		return "victory"
	if _living(party).is_empty():
		return "defeat"
	return ""


func _party_turn(actor: Combatant) -> void:
	_highlight(actor, true)
	var skill_id: String
	var target: Combatant
	if Game.autotest:
		var pick := _auto_pick(actor)
		skill_id = pick[0]
		target = pick[1]
	else:
		_say("%s's turn. Choose an action." % actor.name)
		_choice = []
		_picked = false
		_show_skills(actor)
		while not _picked:
			await get_tree().process_frame
		skill_id = _choice[0]
		target = _choice[1]
	_clear_menu()
	_highlight(actor, false)
	await _use(actor, skill_id, target)


## The auto-test's (and a simple AI's) choice: heal a hurt ally if it can, else hit the weakest enemy.
func _auto_pick(actor: Combatant) -> Array:
	for s in actor.skills:
		var sk := Game.skill(s)
		if sk.get("kind") == "heal" and actor.can_use(s):
			for ally in _living(party):
				if ally.hp < ally.max_hp * 0.4:
					return [s, ally]
	var best := "attack"
	for s in actor.skills:
		var sk := Game.skill(s)
		if sk.get("kind") == "damage" and actor.can_use(s) and float(sk.get("power", 1)) > float(Game.skill(best).get("power", 1)):
			best = s
	var foes := _living(enemies)
	foes.sort_custom(func(a: Combatant, b: Combatant) -> bool: return a.hp < b.hp)
	return [best, foes[0]]


func _enemy_turn(actor: Combatant) -> void:
	_highlight(actor, true)
	await Game.wait(0.4)
	var usable: Array = actor.skills.filter(func(s): return actor.can_use(s))
	if usable.is_empty():
		usable = ["attack"]
	var skill_id: String = usable[Game.rng.randi() % usable.size()]
	var targets := _living(party)
	var target: Combatant = targets[Game.rng.randi() % targets.size()]
	_highlight(actor, false)
	await _use(actor, skill_id, target)


func _use(actor: Combatant, skill_id: String, target: Combatant) -> void:
	var sk := Game.skill(skill_id)
	actor.mp -= int(sk.get("mp", 0))
	var kind := str(sk.get("kind", "damage"))
	var who := str(sk.get("target", "enemy"))
	var power := float(sk.get("power", 1.0))
	var sname := str(sk.get("name", skill_id))
	match kind:
		"heal":
			var t: Combatant = target if target != null else actor
			var got := t.heal(int(power))
			_say("%s uses %s! %s recovers %d HP." % [actor.name, sname, t.name, got])
			_refresh(t)
		"buff":
			actor.atk_mult *= power
			_say("%s uses %s! Attack rises." % [actor.name, sname])
		_:
			var victims: Array[Combatant] = []
			if who == "all_enemies":
				victims = _living(party) if actor.is_enemy else _living(enemies)
			elif target != null and target.alive():
				victims = [target]
			else:
				var pool: Array[Combatant] = _living(party) if actor.is_enemy else _living(enemies)
				if not pool.is_empty():
					victims = [pool[0]]
			var parts: PackedStringArray = []
			for v in victims:
				var dmg := actor.damage_to(v, power)
				v.take_damage(dmg)
				parts.append("%s takes %d%s" % [v.name, dmg, " and falls" if not v.alive() else ""])
				_refresh(v)
				_flash(v)
			_say("%s uses %s! %s." % [actor.name, sname, ", ".join(parts)])
	_refresh(actor)
	await Game.wait(0.9)


func _highlight(c: Combatant, on: bool) -> void:
	var pic: Control = _views[c]["pic"]
	pic.scale = Vector2(1.08, 1.08) if on else Vector2.ONE


func _flash(c: Combatant) -> void:
	if Game.autotest:
		return
	var pic: Control = _views[c]["pic"]
	var tw := create_tween()
	tw.tween_property(pic, "modulate", Color(1, 0.3, 0.3), 0.08)
	tw.tween_property(pic, "modulate", Color.WHITE, 0.2)


# --- player menu --------------------------------------------------------------------------------------------------
func _clear_menu() -> void:
	for ch in _menu.get_children():
		ch.queue_free()


func _show_skills(actor: Combatant) -> void:
	_clear_menu()
	for s in actor.skills:
		var sk := Game.skill(s)
		var btn := Button.new()
		var cost := int(sk.get("mp", 0))
		btn.text = str(sk.get("name", s)) + ("  (%d MP)" % cost if cost > 0 else "")
		btn.disabled = not actor.can_use(s)
		btn.add_theme_font_size_override("font_size", 22)
		btn.pressed.connect(_on_skill.bind(actor, s))
		_menu.add_child(btn)
	if _menu.get_child_count() > 0:
		(_menu.get_child(0) as Button).grab_focus.call_deferred()


func _on_skill(actor: Combatant, skill_id: String) -> void:
	var who := str(Game.skill(skill_id).get("target", "enemy"))
	if who == "all_enemies" or who == "self":
		_choice = [skill_id, null if who == "all_enemies" else actor]
		_picked = true
		return
	_clear_menu()
	var pool: Array[Combatant] = _living(party) if who == "ally" else _living(enemies)
	for t in pool:
		var btn := Button.new()
		btn.text = "%s  (%d HP)" % [t.name, t.hp]
		btn.add_theme_font_size_override("font_size", 22)
		btn.pressed.connect(func() -> void:
			_choice = [skill_id, t]
			_picked = true)
		_menu.add_child(btn)
	var back := Button.new()
	back.text = "Back"
	back.pressed.connect(_show_skills.bind(actor))
	_menu.add_child(back)
	(_menu.get_child(0) as Button).grab_focus.call_deferred()
