"""Text for /summarize: a player's numbers, written up as a short paragraph by Gemini.

Only numbers are sent. The nickname, the weapon names, the IDs and anything typed by people (ban reasons, reports)
stay here: the AI writes "PLAYER" and "WEAPON_A", which are replaced afterwards, and the line about bans and reports is
made by the bot.
"""

import re
from datetime import datetime

import aiohttp

from utils.database import hs_percentage, kd_ratio
from utils.tiers import tier_name, tier_of

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models"
TIMEOUT_SECONDS = 30
MAX_LENGTH = 1500
LETTERS = "ABCDE"
STEAM64_BASE = 76561197960265728

INSTRUCTIONS = (
    "You summarize the statistics of one Counter-Strike 1.6 player for the server's manager. "
    "Write one paragraph of 3 to 5 short sentences in plain English, no lists, no headings, no markdown. "
    "Call the player PLAYER, exactly like that, and use 'they'. "
    "Weapons are called WEAPON_A, WEAPON_B and so on: always write that name in full, exactly like that. "
    "Use only the facts given and copy numbers exactly. Do not guess at reasons or personality. "
    "Cover how much and how recently they play, how good they are next to the server average, "
    "their most used weapons, and how this season compares with their all-time numbers. Leave out what is not remarkable."
)


class SummaryError(Exception):
    """Gemini gave no usable text. The message is safe to show: it never holds the key."""


def ban_ids(row):
    """The game IDs a rank row can be banned under. Empty when it cannot be told (an account without a Steam ID)."""
    key = row["Player"] or ""
    if not key.startswith("ACCOUNT:"):
        return [key]
    steam64 = str(row.get("Steam ID") or "")
    number = int(steam64) - STEAM64_BASE if re.fullmatch(r"7656119\d{10}", steam64) else -1
    return [f"STEAM_0:{number % 2}:{number // 2}"] if number >= 0 else []


def days_since(text, now):
    """Days since a rank table date ("MM/DD/YYYY - HH:MM:SS"), None if there is none."""
    try:
        return max(0, (now - datetime.strptime(text or "", "%m/%d/%Y - %H:%M:%S")).days)
    except ValueError:
        return None


def _ago(days):
    return f"{days} day{'' if days == 1 else 's'} ago" if days else "within the last day"


def _numbers(row):
    kills, shots = int(row["Kills"] or 0), int(row["Shots"] or 0)
    accuracy = f", accuracy {round(int(row['Hits'] or 0) / shots * 100, 1)}%" if shots else ""
    return (f"playtime {round(int(row['Played Time'] or 0) / 3600)} hours, {kills} kills, {int(row['Deaths'] or 0)} deaths, "
            f"kill/death ratio {kd_ratio(kills, row['Deaths'])}, headshots {hs_percentage(row['Headshots'], kills)}% "
            f"of kills{accuracy}, {int(row['Assists'] or 0)} assists, {int(row['MVP'] or 0)} MVP awards, "
            f"{int(row['Rounds Won'] or 0)} rounds won, bombs planted {int(row['Planted'] or 0)}, "
            f"bombs defused {int(row['Defused'] or 0)}")


def build_facts(career, season, weapons, average, now):
    """The facts sent to the AI, one per line. ``season`` is None for a player who has not played this season."""
    lines = [f"All time: {_numbers(career)}"]
    first, last = days_since(career["First Login"], now), days_since(career["Last Login"], now)
    if first is not None:
        lines.append(f"First seen: {_ago(first)}")
    if career["Online"]:
        lines.append("Last seen: on the server right now")
    elif last is not None:
        lines.append(f"Last seen: {_ago(last)}")
    if weapons:
        lines.append("Most kills with, all time: " + ", ".join(
            f"WEAPON_{letter} {kills}" for letter, weapon in zip(LETTERS, weapons) for kills in weapon.values()))
    if season is None:
        lines.append("This season: has not played")
    else:
        lines.append(f"This season: level {int(season['Player Level'] or 0)}, {_numbers(season)}")
        place, ranked = int(season["Tier Place"] or 0), int(season["Tier Players"] or 0)
        tier = tier_of(place, ranked, int(season["Ranked Rounds"] or 0), int(season["Tier Min Rounds"] or 0))
        lines.append(f"Rank this season: {tier_name(tier)}, place {place} of {ranked} ranked players" if tier
                     else "Rank this season: Unranked")
    if average and average["kills"]:
        lines.append(f"Server average, players with 10 hours or more: kill/death ratio "
                     f"{kd_ratio(int(average['kills']), int(average['deaths'] or 0))}, headshots "
                     f"{hs_percentage(int(average['headshots'] or 0), int(average['kills']))}% of kills")
    return "\n".join(lines)


def record_line(bans, reports):
    """Bans and /calladmin reports, written by the bot. ``bans`` is newest first, None when it could not be checked."""
    if bans is None:
        text = "Bans could not be checked."
    elif not bans:
        text = "No bans on record."
    else:
        when = datetime.fromtimestamp(int(bans[0]["ban_created"])).strftime("%d %b %Y")
        last = f"{bans[0]['ban_reason'] or 'no reason given'}, {when}"
        text = f"Banned once ({last})." if len(bans) == 1 else f"Banned {len(bans)} times (last: {last})."
    if reports:
        text += f" Reported by players {'once' if reports == 1 else f'{reports} times'}."
    return text


def put_names(text, name, weapons):
    """The real names in place of PLAYER and WEAPON_A. ``weapons`` as given to build_facts."""
    names = {letter: next(iter(weapon)) for letter, weapon in zip(LETTERS, weapons)}

    def real(match):
        if match[0] == "PLAYER":
            return name
        if match[1] not in names:   # a weapon that was not in the facts, or "weapons A and B"
            raise SummaryError("Gemini mixed up the weapons")
        return names[match[1]]

    # One pass, so a nickname that looks like a stand-in is left alone.
    return re.sub(r"\bPLAYER\b|\b(?:WEAPON|[Ww]eapon)(?:_|\s)([A-Z])\b|\b(?:WEAPONS|[Ww]eapons)(?:_|\s)[A-Z]\b", real, text)


def _read_reply(data):
    candidate = (data.get("candidates") or [{}])[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    text = " ".join("".join(p.get("text", "") for p in parts if not p.get("thought")).split())
    if candidate.get("finishReason") != "STOP" or not text:
        raise SummaryError("Gemini gave no answer")
    return text[:MAX_LENGTH]


async def ask_gemini(facts, key, model, url=GEMINI_URL):
    """The paragraph for ``facts``; SummaryError when there is none."""
    body = {
        "systemInstruction": {"parts": [{"text": INSTRUCTIONS}]},
        "contents": [{"role": "user", "parts": [{"text": facts}]}],
        "generationConfig": {"maxOutputTokens": 2000, "thinkingConfig": {"thinkingLevel": "LOW"}},
    }
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)) as session:
            async with session.post(f"{url}/{model}:generateContent", json=body,
                                    headers={"x-goog-api-key": key}) as response:
                if response.status == 429:
                    raise SummaryError("the free Gemini limit is used up for now")
                if response.status != 200:
                    raise SummaryError(f"Gemini answered with error {response.status}")
                return _read_reply(await response.json())
    except (aiohttp.ClientError, TimeoutError, ValueError) as e:
        raise SummaryError(f"Gemini could not be reached ({type(e).__name__})") from None
