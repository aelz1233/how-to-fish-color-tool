using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using UnityEngine;

namespace HtfGreen;

public static class ColorAgent
{
    private static readonly BindingFlags PrivateInstance = BindingFlags.Instance | BindingFlags.NonPublic;
    private static readonly int Pid = Process.GetCurrentProcess().Id;
    private static readonly string LogPath = Path.Combine(Path.GetTempPath(), $"htf-color-{Pid}.log");
    private const float SlotSize = 9.72973f;
    private static Vector3 _finalLocalPosition;
    private static float _holdUntil;
    private static bool _hasFinalPosition;
    private static readonly Dictionary<Weapon, int[]> WeaponBaseDamage = new Dictionary<Weapon, int[]>();
    private static readonly Dictionary<Melee, int[]> MeleeBaseDamage = new Dictionary<Melee, int[]>();
    private static readonly FieldInfo BulletUpgradesField = typeof(Attachments).GetField("_bulletUpgrades", PrivateInstance)!;
    private static readonly FieldInfo SharpnessUpgradesField = typeof(Melee).GetField("_sharpnessUpgrades", PrivateInstance)!;
    private static readonly FieldInfo BulletDamageField = typeof(BulletUpgrade).GetField("_damage", PrivateInstance)!;
    private static readonly FieldInfo SharpnessDamageField = typeof(SharpnessUpgrade).GetField("_damage", PrivateInstance)!;
    private static int _damageMultiplier = 1;
    private static float _nextDamageRefresh;

    public static void BeforeEndRoulette(int selectedColor)
    {
        if (selectedColor < 0 || selectedColor > 2) return;
        try
        {
            var casino = LocalCasino.Instance;
            if (casino == null || !(Server.Instance && Server.Instance.IsServerInitialized)) return;
            var type = typeof(LocalCasino);
            var wheel = (Transform)type.GetField("_wheel", PrivateInstance)!.GetValue(casino)!;
            var ball = (Rigidbody)type.GetField("_ball", PrivateInstance)!.GetValue(casino)!;
            var marker = (Transform)type.GetField("_ballAngleObject", PrivateInstance)!.GetValue(casino)!;
            var offset = wheel.position - marker.position;
            float radius = new Vector2(offset.x, offset.z).magnitude;
            if (radius < 0.15f || radius > 1f) radius = 0.25f;
            int slot = selectedColor == 2 ? 0 : selectedColor == 0 ? 1 : 2;
            float angle = wheel.eulerAngles.y + (slot + 0.5f) * SlotSize;
            Vector3 towardWheel = Quaternion.Euler(0f, angle, 0f) * Vector3.forward;
            Vector3 targetMarker = wheel.position - towardWheel * radius;
            targetMarker.y = wheel.position.y + 0.09f;
            ball.position = targetMarker;
            ball.transform.position = targetMarker;
            marker.position = targetMarker;
            ball.linearVelocity = Vector3.zero;
            ball.angularVelocity = Vector3.zero;
            Physics.SyncTransforms();
            _holdUntil = Time.realtimeSinceStartup + 3f;
            var result = type.GetMethod("GetRouletteColorFromBall", PrivateInstance)!.Invoke(casino, null);
            File.AppendAllText(LogPath, $"{DateTime.UtcNow:O}|selected={selectedColor}|positioned={result}|wheel={wheel.eulerAngles.y:R}|ball={ball.position}|marker={marker.position}\n");
        }
        catch (Exception ex)
        {
            File.AppendAllText(LogPath, $"{DateTime.UtcNow:O}|error={ex}\n");
        }
    }

    public static void AfterEndRoulette()
    {
        var casino = LocalCasino.Instance;
        if (casino == null) return;
        var ball = (Rigidbody)typeof(LocalCasino).GetField("_ball", PrivateInstance)!.GetValue(casino)!;
        _finalLocalPosition = ball.transform.localPosition;
        _hasFinalPosition = true;
        KeepFinalPosition();
    }

    public static void KeepFinalPosition()
    {
        if (!_hasFinalPosition) return;
        try
        {
            var casino = LocalCasino.Instance;
            if (casino == null) return;
            var type = typeof(LocalCasino);
            if ((bool)type.GetField("_isPlaying", PrivateInstance)!.GetValue(casino)!)
            {
                _hasFinalPosition = false;
                return;
            }
            var spinning = (bool)type.GetField("_isSpinning", PrivateInstance)!.GetValue(casino)!;
            if (!spinning && Time.realtimeSinceStartup >= _holdUntil)
            {
                _hasFinalPosition = false;
                return;
            }
            var ball = (Rigidbody)type.GetField("_ball", PrivateInstance)!.GetValue(casino)!;
            ball.transform.localPosition = _finalLocalPosition;
            var marker = (Transform)type.GetField("_ballAngleObject", PrivateInstance)!.GetValue(casino)!;
            marker.position = ball.transform.position;
        }
        catch (Exception ex)
        {
            _hasFinalPosition = false;
            File.AppendAllText(LogPath, $"{DateTime.UtcNow:O}|hold_error={ex}\n");
        }
    }

    public static int ResetDollarBalance()
    {
        var manager = MoneyManager.Instance;
        if (manager == null || !manager.IsServerInitialized) return -1;
        var player = Player.LocalPlayer;
        if (player == null) return -2;
        int amount = manager._money.Value;
        if (amount > 0) MoneyManager.RemoveMoney(amount, player);
        return manager._money.Value;
    }

    public static int SetAllWeaponDamage(int multiplier)
    {
        if (multiplier != 1 && multiplier != 2 && multiplier != 5 && multiplier != 10) return -3;
        if (multiplier == 1)
        {
            _damageMultiplier = 1;
            RestoreWeaponDamage();
            return 0;
        }
        _damageMultiplier = multiplier;
        _nextDamageRefresh = 0f;
        return ApplyOwnedWeaponDamage();
    }

    public static void MaintainWeaponDamage()
    {
        if (_damageMultiplier == 1 || Time.realtimeSinceStartup < _nextDamageRefresh) return;
        _nextDamageRefresh = Time.realtimeSinceStartup + 0.2f;
        try { ApplyOwnedWeaponDamage(); }
        catch (Exception ex) { File.AppendAllText(LogPath, $"{DateTime.UtcNow:O}|damage_error={ex}\n"); }
    }

    private static int ApplyOwnedWeaponDamage()
    {
        var player = Player.LocalPlayer;
        if (player == null || player.Inventory == null) return -1;
        var seen = new HashSet<Item>();
        int count = 0;
        foreach (var pair in player.Inventory._items)
            if (pair.Value != null && seen.Add(pair.Value) && ApplyItemDamage(pair.Value)) count++;
        var held = player.Holding.HeldItem;
        if (held != null && seen.Add(held) && ApplyItemDamage(held)) count++;
        var selected = player.Inventory.SyncedCurItem;
        if (selected != null && seen.Add(selected) && ApplyItemDamage(selected)) count++;
        return count;
    }

    private static bool ApplyItemDamage(Item item)
    {
        var weapon = item.Weapon != null ? item.Weapon : item.GetComponent<Weapon>();
        if (weapon != null)
        {
            var upgrades = (BulletUpgrade[])BulletUpgradesField.GetValue(weapon.Attachments)!;
            if (!WeaponBaseDamage.TryGetValue(weapon, out var original) || original.Length != upgrades.Length)
            {
                var prefab = GameInfo.GetSpawnable(item.ID);
                var prefabWeapon = prefab != null ? prefab.GetComponent<Weapon>() : null;
                var prefabUpgrades = prefabWeapon != null && prefabWeapon.Attachments != null
                    ? (BulletUpgrade[])BulletUpgradesField.GetValue(prefabWeapon.Attachments)! : null;
                original = Array.ConvertAll(prefabUpgrades != null && prefabUpgrades.Length == upgrades.Length ? prefabUpgrades : upgrades,
                    upgrade => upgrade.Damage);
                WeaponBaseDamage[weapon] = original;
            }
            for (int i = 0; i < upgrades.Length; i++)
                BulletDamageField.SetValue(upgrades[i], (int)Math.Min(1000000L, (long)original[i] * _damageMultiplier));
            return true;
        }

        var melee = item.Melee != null ? item.Melee : item.GetComponent<Melee>();
        if (melee != null)
        {
            var upgrades = (SharpnessUpgrade[])SharpnessUpgradesField.GetValue(melee)!;
            if (!MeleeBaseDamage.TryGetValue(melee, out var original) || original.Length != upgrades.Length)
            {
                var prefab = GameInfo.GetSpawnable(item.ID);
                var prefabMelee = prefab != null ? prefab.GetComponent<Melee>() : null;
                var prefabUpgrades = prefabMelee != null ? (SharpnessUpgrade[])SharpnessUpgradesField.GetValue(prefabMelee)! : null;
                original = Array.ConvertAll(prefabUpgrades != null && prefabUpgrades.Length == upgrades.Length ? prefabUpgrades : upgrades,
                    upgrade => upgrade.Damage);
                MeleeBaseDamage[melee] = original;
            }
            for (int i = 0; i < upgrades.Length; i++)
                SharpnessDamageField.SetValue(upgrades[i], (int)Math.Min(1000000L, (long)original[i] * _damageMultiplier));
            return true;
        }

        return false;
    }

    private static void RestoreWeaponDamage()
    {
        foreach (var pair in WeaponBaseDamage)
        {
            if (pair.Key == null || pair.Key.Attachments == null) continue;
            var upgrades = (BulletUpgrade[])BulletUpgradesField.GetValue(pair.Key.Attachments)!;
            for (int i = 0; i < Math.Min(upgrades.Length, pair.Value.Length); i++)
                BulletDamageField.SetValue(upgrades[i], pair.Value[i]);
        }
        foreach (var pair in MeleeBaseDamage)
        {
            if (pair.Key == null) continue;
            var upgrades = (SharpnessUpgrade[])SharpnessUpgradesField.GetValue(pair.Key)!;
            for (int i = 0; i < Math.Min(upgrades.Length, pair.Value.Length); i++)
                SharpnessDamageField.SetValue(upgrades[i], pair.Value[i]);
        }
        WeaponBaseDamage.Clear();
        MeleeBaseDamage.Clear();
    }
}
