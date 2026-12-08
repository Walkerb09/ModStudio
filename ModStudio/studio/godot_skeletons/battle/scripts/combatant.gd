class_name Combatant
extends RefCounted
## One fighter in a battle: a party member or an enemy. Built from an entry in battle.json.

var id := ""
var name := ""
var is_enemy := false
var max_hp := 1
var hp := 1
var max_mp := 0
var mp := 0
var atk := 10
var def := 5
var spd := 10
var skills: Array = []
var sprite := ""
var color := Color.WHITE
var atk_mult := 1.0          # raised by "buff" skills for the rest of the battle


static func from_dict(d: Dictionary, enemy: bool) -> Combatant:
	var c := Combatant.new()
	c.id = str(d.get("id", "unit"))
	c.name = str(d.get("name", c.id))
	c.is_enemy = enemy
	c.max_hp = int(d.get("hp", 50))
	c.hp = c.max_hp
	c.max_mp = int(d.get("mp", 0))
	c.mp = c.max_mp
	c.atk = int(d.get("atk", 10))
	c.def = int(d.get("def", 5))
	c.spd = int(d.get("spd", 10))
	c.skills = d.get("skills", ["attack"]).duplicate()
	if not enemy and not ("attack" in c.skills):
		c.skills.push_front("attack")
	c.sprite = str(d.get("sprite", ""))
	c.color = Color.from_string(str(d.get("color", "#ffffff")), Color.WHITE)
	return c


func alive() -> bool:
	return hp > 0


func can_use(skill_id: String) -> bool:
	return mp >= int(Game.skill(skill_id).get("mp", 0))


## Damage this fighter deals to `target` with a skill of the given power (a multiplier of attack).
func damage_to(target: Combatant, power: float) -> int:
	var base := atk * atk_mult * power - target.def * 0.5
	var spread := Game.rng.randf_range(0.9, 1.1)
	return maxi(1, int(round(base * spread)))


func take_damage(amount: int) -> void:
	hp = maxi(0, hp - amount)


func heal(amount: int) -> int:
	var before := hp
	hp = mini(max_hp, hp + amount)
	return hp - before
