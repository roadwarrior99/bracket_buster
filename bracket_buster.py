#!/usr/bin/env python3
"""
bracket_buster.py — NCAA Tournament bracket picker

Fetches live bracket data from the NCAA API and simulates the full tournament
using seed-weighted probabilities with a configurable chaos factor.

Usage:
    python bracket_buster.py --gender mens
    python bracket_buster.py --gender womens --chaos 0.5
    python bracket_buster.py --gender mens --chaos 0.0   # pure seed-based (chalk)
    python bracket_buster.py --gender mens --chaos 1.0   # pure random
    python bracket_buster.py --gender mens --seed 42     # reproducible picks
    python bracket_buster.py --gender mens --simulations 10  # 10 brackets: README_1.md … README_10.md
"""

import argparse
import html
import random
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import requests

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# API endpoint: henrygd/ncaa-api — a free proxy that mirrors ncaa.com JSON
NCAA_API = "https://ncaa-api.henrygd.me/brackets/{sport}/d1/{year}"

# bracketPositionId ranges that indicate each round
# The API uses a flat sequential ID across all positions in the bracket.
ROUND_BY_BRACKET_POS = [
    (range(100, 200), 1, "First Four"),
    (range(200, 300), 2, "Round of 64"),
    (range(300, 400), 3, "Round of 32"),
    (range(400, 500), 4, "Sweet 16"),
    (range(500, 600), 5, "Elite Eight"),
    (range(600, 700), 6, "Final Four"),
    (range(700, 800), 7, "Championship"),
]

# sectionId → region name (populated at runtime from API data)
FIRST_FOUR_SECTION = 1
FINAL_FOUR_SECTION = 6


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Team:
    name: str
    seed: int
    region: str


@dataclass
class Game:
    team1: Team
    team2: Team
    winner: Optional[Team] = None
    round_num: int = 0
    round_name: str = ""


@dataclass
class BracketResults:
    gender: str
    chaos: float
    year: int
    region_names: dict = field(default_factory=dict)   # sectionId -> display name
    regions: dict = field(default_factory=dict)         # region name -> list of rounds (each = list of Games)
    first_four: list = field(default_factory=list)
    final_four: list = field(default_factory=list)
    championship: Optional[Game] = None
    champion: Optional[Team] = None


# ---------------------------------------------------------------------------
# Data fetching & parsing
# ---------------------------------------------------------------------------

def _round_for_pos(pos: int) -> tuple[int, str]:
    for pos_range, round_num, round_name in ROUND_BY_BRACKET_POS:
        if pos in pos_range:
            return round_num, round_name
    return 0, "Unknown"


def _cache_path(gender: str, year: int) -> str:
    sport = "basketball-men" if gender == "mens" else "basketball-women"
    return f".cache_{sport}_{year}.json"


def fetch_bracket(gender: str, no_cache: bool = False) -> BracketResults:
    """
    Fetch and parse the NCAA tournament bracket from ncaa-api.henrygd.me.
    Raw API responses are cached to a local JSON file so repeated runs don't
    hit the server. Use --no-cache to force a fresh fetch.
    """
    sport = "basketball-men" if gender == "mens" else "basketball-women"
    year = datetime.now().year
    url = NCAA_API.format(sport=sport, year=year)
    cache_file = _cache_path(gender, year)

    data = None
    if not no_cache:
        try:
            import json as _json
            with open(cache_file) as f:
                data = _json.load(f)
            print(f"  Loaded from cache ({cache_file})")
        except FileNotFoundError:
            pass

    if data is None:
        print(f"  Fetching from {url} ...", end=" ", flush=True)
        try:
            resp = requests.get(url, headers={"User-Agent": "bracket-buster/1.0"}, timeout=10)
            resp.raise_for_status()
            data = resp.json()
        except requests.HTTPError as e:
            print(f"HTTP {e.response.status_code}")
            sys.exit(1)
        except requests.RequestException as e:
            print(f"network error: {e}")
            sys.exit(1)

        import json as _json
        with open(cache_file, "w") as f:
            _json.dump(data, f)
        print(f"OK (cached to {cache_file})")

    championships = data.get("championships") or []
    if not championships:
        print("no data returned")
        sys.exit(1)

    champ = championships[0]
    print(f"OK — {champ.get('title', 'bracket found')}")

    # Build sectionId → region name map
    section_to_region: dict[int, str] = {}
    for r in champ.get("regions", []):
        sid = r["sectionId"]
        title = html.unescape(r.get("title") or r.get("abbreviation") or "").strip()
        if title:
            section_to_region[sid] = title.title()

    # Build a lookup: bracketPositionId -> list of Team objects in that slot
    pos_to_teams: dict[int, list[Team]] = {}
    total_teams = 0

    for g in champ["games"]:
        sec = g["sectionId"]
        region_name = section_to_region.get(sec, f"Region {sec}")
        pos = g["bracketPositionId"]
        teams: list[Team] = []
        for t in g["teams"]:
            name = t.get("nameShort") or t.get("nameFull") or "TBD"
            seed = t.get("seed")
            if name != "TBD" and seed is not None:
                teams.append(Team(name=name, seed=int(seed), region=region_name))
                total_teams += 1
        pos_to_teams[pos] = teams

    if total_teams == 0:
        gender_label = "Men's" if gender == "mens" else "Women's"
        print(f"\nNo team data found for the {year} {gender_label} bracket.")
        print("The bracket may not have been announced yet — check back after Selection Sunday.")
        sys.exit(1)

    return pos_to_teams, section_to_region, champ, year


# ---------------------------------------------------------------------------
# Simulation engine
# ---------------------------------------------------------------------------

def win_probability(seed1: int, seed2: int, chaos: float) -> float:
    """
    Probability that seed1 beats seed2.

    chaos=0.0 → pure seed-weighted (lower seed always more likely to win)
    chaos=1.0 → pure random (50/50 regardless of seed)
    """
    base_prob = seed2 / (seed1 + seed2)
    return base_prob * (1.0 - chaos) + 0.5 * chaos


def pick_winner(team1: Team, team2: Team, chaos: float) -> Team:
    prob1 = win_probability(team1.seed, team2.seed, chaos)
    return team1 if random.random() < prob1 else team2


def simulate_tournament(
    pos_to_teams: dict,
    section_to_region: dict,
    champ_data: dict,
    year: int,
    gender: str,
    chaos: float,
) -> BracketResults:
    """
    Simulate the full tournament by walking the bracket graph.
    The bracket is a DAG: each game feeds its winner into a successor game
    via victorBracketPositionId.
    """
    results = BracketResults(
        gender=gender,
        chaos=chaos,
        year=year,
        region_names=section_to_region,
    )

    # pos_winner[pos] = the team that WON the game at bracketPositionId=pos
    pos_winner: dict[int, Team] = {}

    # feeds_into[target_pos] = [source_pos, ...] — which completed games supply
    # a participant to the game at target_pos
    feeds_into: dict[int, list[int]] = {}
    for g in champ_data["games"]:
        vpos = g.get("victorBracketPositionId")
        if vpos is not None:
            feeds_into.setdefault(vpos, []).append(g["bracketPositionId"])

    # Process all games in bracketPositionId order.
    # This guarantees predecessors are always resolved before successors because
    # First Four (1xx) < R64 (2xx) < R32 (3xx) < Sweet16 (4xx) < E8 (5xx) < FF (6xx) < Champ (7xx).
    for g in sorted(champ_data["games"], key=lambda x: x["bracketPositionId"]):
        pos = g["bracketPositionId"]
        sec = g["sectionId"]
        region_name = section_to_region.get(sec, f"Section {sec}")
        rnum, round_name = _round_for_pos(pos)

        # Participants = teams already assigned to this slot (0, 1, or 2)
        participants: list[Team] = list(pos_to_teams.get(pos, []))

        # Add winners of predecessor games (victor → this slot)
        for src_pos in feeds_into.get(pos, []):
            winner = pos_winner.get(src_pos)
            if winner is not None and winner not in participants:
                participants.append(winner)

        if len(participants) < 2:
            continue  # incomplete bracket slot — skip

        t1, t2 = participants[0], participants[1]
        game = Game(team1=t1, team2=t2, round_num=rnum, round_name=round_name)
        game.winner = pick_winner(t1, t2, chaos)
        pos_winner[pos] = game.winner

        # Bucket the game into results
        if rnum == 1:
            results.first_four.append(game)
        elif rnum == 6:
            results.final_four.append(game)
        elif rnum == 7:
            results.championship = game
            results.champion = game.winner
        else:
            results.regions.setdefault(region_name, {}).setdefault(rnum, []).append(game)

    return results


# ---------------------------------------------------------------------------
# Output formatting
# ---------------------------------------------------------------------------

ROUND_LABELS = {
    1: "First Four",
    2: "Round of 64",
    3: "Round of 32",
    4: "Sweet 16",
    5: "Elite Eight",
    6: "Final Four",
    7: "Championship",
}


def _t(team: Team) -> str:
    return f"({team.seed}) {team.name}"


def format_bracket_md(results: BracketResults) -> str:
    gender_label = "Men's" if results.gender == "mens" else "Women's"
    chaos_pct = int(results.chaos * 100)
    chaos_desc = (
        "pure chalk (seed-based)" if results.chaos == 0.0
        else "pure chaos (random)" if results.chaos == 1.0
        else f"{chaos_pct}% chaos factor"
    )

    lines = [
        f"# {results.year} NCAA {gender_label} Tournament — Bracket Picks",
        f"",
        f"> **Chaos factor:** `{results.chaos}` — {chaos_desc}  ",
        f"> *0.0 = seeds always win · 1.0 = every game is a coin flip*",
        f"",
    ]

    def game_row(g: Game) -> str:
        t1 = f"**{_t(g.team1)}**" if g.winner == g.team1 else _t(g.team1)
        t2 = f"**{_t(g.team2)}**" if g.winner == g.team2 else _t(g.team2)
        w = f"🏆 {_t(g.winner)}" if g.winner else "TBD"
        return f"| {t1} | vs | {t2} | {w} |"

    def game_table(game_list: list[Game]) -> list[str]:
        return (
            ["| Team 1 | | Team 2 | Winner |", "|---|---|---|---|"]
            + [game_row(g) for g in game_list]
            + [""]
        )

    # First Four
    if results.first_four:
        lines += ["## First Four", ""]
        lines += game_table(results.first_four)

    # Regional rounds (2–5)
    for region_name, rounds_dict in sorted(results.regions.items()):
        lines += [f"## {region_name} Region", ""]
        for rnum in sorted(rounds_dict):
            lines += [f"### {ROUND_LABELS.get(rnum, f'Round {rnum}')}", ""]
            lines += game_table(rounds_dict[rnum])

        # Regional champion = winner of the Elite Eight game in this region
        elite_eight = rounds_dict.get(5, [])
        if elite_eight and elite_eight[0].winner:
            lines += [f"> **{region_name} Champion:** {_t(elite_eight[0].winner)}", ""]

    # Final Four
    lines += ["---", "", "## Final Four", ""]
    lines += game_table(results.final_four)

    # Championship
    if results.championship:
        lines += ["## Championship", ""]
        lines += game_table([results.championship])

    # Champion banner
    if results.champion:
        lines += [
            "---",
            "",
            f"## 🏆 {results.year} National Champion",
            "",
            f"### {_t(results.champion)}",
            "",
        ]

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Bracket evaluation
# ---------------------------------------------------------------------------

# Matches game rows:  | **(seed) name** | vs | (seed) name | 🏆 (seed) name |
_GAME_ROW_RE = re.compile(
    r"\|\s*\*{0,2}\((\d+)\)\s*(.+?)\*{0,2}\s*\|"   # team 1 (possibly bolded)
    r"\s*vs\s*\|"                                     # vs separator
    r"\s*\*{0,2}\((\d+)\)\s*(.+?)\*{0,2}\s*\|"      # team 2 (possibly bolded)
    r"\s*(?:🏆|:trophy:)\s*\((\d+)\)\s*(.+?)\s*\|"  # winner
)
_CHAOS_RE    = re.compile(r"Chaos factor.*?`([\d.]+)`")
_CHAMPION_RE = re.compile(r"##\s+(?:🏆|:trophy:).*National Champion\s*\n+###\s+\((\d+)\)\s+(.+)", re.MULTILINE)


def _parse_bracket_file(filepath: str) -> dict:
    """Parse a bracket markdown file into chaos factor, game list, and champion."""
    with open(filepath, encoding="utf-8") as f:
        content = f.read()

    chaos = None
    m = _CHAOS_RE.search(content)
    if m:
        chaos = float(m.group(1))

    champion = None
    m = _CHAMPION_RE.search(content)
    if m:
        champion = {"seed": int(m.group(1)), "name": m.group(2).strip()}

    games = []
    for m in _GAME_ROW_RE.finditer(content):
        s1, n1, s2, n2, ws, wn = m.groups()
        games.append({
            "team1":  {"seed": int(s1), "name": n1.strip()},
            "team2":  {"seed": int(s2), "name": n2.strip()},
            "winner": {"seed": int(ws), "name": wn.strip()},
        })

    return {"chaos": chaos, "games": games, "champion": champion}


def _name_matches(name: str, query: str) -> bool:
    return query.lower() in name.lower()


def _bracket_prob(games: list[dict], chaos: float) -> tuple[float, list[dict]]:
    """
    Compute the joint probability of every game outcome in a bracket.
    Returns (log10_probability, annotated_game_list).
    Uses log-space to avoid floating-point underflow across 63 games.
    Each annotated game has: team1, team2, winner, loser, prob, is_upset.
    """
    import math
    annotated: list[dict] = []
    log_total = 0.0
    for g in games:
        w = g["winner"]
        t1, t2 = g["team1"], g["team2"]
        loser = t2 if w["seed"] == t1["seed"] and w["name"] == t1["name"] else t1
        prob = win_probability(w["seed"], loser["seed"], chaos)
        is_upset = w["seed"] > loser["seed"]
        log_total += math.log10(prob)
        annotated.append({**g, "loser": loser, "prob": prob, "is_upset": is_upset})
    return log_total, annotated


def evaluate_brackets(team_query: str, file_pattern: str, output_path: str | None = None) -> None:
    """
    For all bracket files matching file_pattern, find simulations where
    team_query won and report the full-bracket probability — the joint
    probability of every game outcome leading to that championship result.
    Optionally writes the full report to output_path as well as the console.
    """
    import glob as _glob

    _out_file = open(output_path, "w", encoding="utf-8") if output_path else None

    def emit(line: str = "") -> None:
        print(line)
        if _out_file:
            _out_file.write(line + "\n")

    files = sorted(_glob.glob(file_pattern))
    if not files:
        print(f"No files found matching: {file_pattern!r}")
        if _out_file:
            _out_file.close()
        sys.exit(1)

    emit(f"\nEvaluating {len(files)} file(s) for winner matching: {team_query!r}\n")

    wins: list[dict] = []
    total = len(files)

    for filepath in files:
        parsed = _parse_bracket_file(filepath)
        chaos = parsed["chaos"]
        champion = parsed["champion"]

        if chaos is None:
            emit(f"  WARNING: could not parse chaos factor from {filepath}, skipping")
            continue
        if champion is None or not _name_matches(champion["name"], team_query):
            continue

        bracket_prob, annotated = _bracket_prob(parsed["games"], chaos)
        upsets = [g for g in annotated if g["is_upset"]]

        wins.append({
            "file":         filepath,
            "champion":     champion,
            "chaos":        chaos,
            "log_prob":     bracket_prob,   # log10; less negative = more likely
            "games":        annotated,
            "upsets":       upsets,
        })

    # -----------------------------------------------------------------------
    # Report
    # -----------------------------------------------------------------------
    emit(f"  Won in {len(wins)}/{total} simulations ({len(wins)/total*100:.1f}%)\n")
    if not wins:
        if _out_file:
            _out_file.close()
        return

    # Higher log_prob (less negative) = more likely bracket
    wins_sorted = sorted(wins, key=lambda x: x["log_prob"], reverse=True)

    # Summary table: one row per winning bracket
    col = max(len(w["file"]) for w in wins_sorted)
    emit(f"  {'File':<{col}}  {'Log₁₀(P)':>10}  {'Upsets':>6}  {'Biggest upset'}")
    emit(f"  {'-'*col}  {'-'*10}  {'-'*6}  {'-'*38}")
    for w in wins_sorted:
        biggest = max(w["upsets"], key=lambda g: g["winner"]["seed"] - g["loser"]["seed"], default=None)
        upset_str = (
            f"({biggest['winner']['seed']}) {biggest['winner']['name']} over "
            f"({biggest['loser']['seed']}) {biggest['loser']['name']}"
            if biggest else "none"
        )
        emit(f"  {w['file']:<{col}}  {w['log_prob']:>10.2f}  {len(w['upsets']):>6}  {upset_str}")

    # Detailed game-by-game breakdown for most and least probable brackets
    for label, entry in [
        ("Most likely bracket",  wins_sorted[0]),
        ("Least likely bracket", wins_sorted[-1] if len(wins) > 1 else None),
    ]:
        if entry is None:
            continue
        emit(f"\n  {label}: [{entry['file']}]")
        emit(f"  log₁₀(bracket probability) = {entry['log_prob']:.2f}  "
             f"({len(entry['upsets'])} upsets)  chaos={entry['chaos']}")
        emit()
        emit(f"  {'Winner':<28}  {'Loser':<28}  {'P(result)':>9}")
        emit(f"  {'-'*28}  {'-'*28}  {'-'*9}")
        for g in entry["games"]:
            upset_flag = "  *** UPSET" if g["is_upset"] else ""
            w_str = f"({g['winner']['seed']}) {g['winner']['name']}"
            l_str = f"({g['loser']['seed']}) {g['loser']['name']}"
            emit(f"  {w_str:<28}  {l_str:<28}  {g['prob']:>8.1%}{upset_flag}")

    if _out_file:
        _out_file.close()
        print(f"\nEvaluation saved to {output_path}")


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="NCAA Tournament bracket picker — seed-weighted simulation with chaos.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python bracket_buster.py --gender mens
  python bracket_buster.py --gender womens --chaos 0.4
  python bracket_buster.py --gender mens --chaos 0.0   # chalk bracket
  python bracket_buster.py --gender mens --chaos 1.0   # pure chaos
  python bracket_buster.py --gender mens --seed 42     # reproducible picks
  python bracket_buster.py --gender mens --simulations 10  # 10 brackets: README_1.md … README_10.md
  python bracket_buster.py --evaluate "Duke" --files "README_*.md"
        """,
    )

    # Simulation arguments
    parser.add_argument(
        "--gender",
        choices=["mens", "womens"],
        help="Tournament to simulate: mens or womens",
    )
    parser.add_argument(
        "--chaos",
        type=float,
        default=0.2,
        metavar="0.0–1.0",
        help="Chaos factor: 0.0 = pure seed-based, 1.0 = pure random (default: 0.2)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        metavar="N",
        help="Random seed for reproducible results",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="README.md",
        help="Output file path (default: README.md)",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Bypass the local cache and fetch fresh data from the API",
    )
    parser.add_argument(
        "--simulations",
        type=int,
        default=1,
        metavar="N",
        help="Number of simulations to run; output files are numbered (default: 1)",
    )

    # Evaluation arguments
    parser.add_argument(
        "--evaluate",
        type=str,
        default=None,
        metavar="TEAM",
        help="Evaluate bracket files: find simulations where TEAM won and report path probabilities",
    )
    parser.add_argument(
        "--files",
        type=str,
        default=None,
        metavar="PATTERN",
        help="Glob pattern for bracket files to evaluate (e.g. 'README_*.md')",
    )

    args = parser.parse_args()

    # --- Evaluate mode ---
    if args.evaluate is not None:
        if args.files is None:
            parser.error("--evaluate requires --files PATTERN")
        out = args.output if args.output != "README.md" else None
        evaluate_brackets(args.evaluate, args.files, output_path=out)
        return

    # --- Simulate mode ---
    if args.gender is None:
        parser.error("--gender is required when not using --evaluate")

    if not 0.0 <= args.chaos <= 1.0:
        parser.error("--chaos must be between 0.0 and 1.0")
    if args.simulations < 1:
        parser.error("--simulations must be at least 1")

    if args.seed is not None:
        random.seed(args.seed)
        print(f"Random seed: {args.seed}")

    gender_label = "Men's" if args.gender == "mens" else "Women's"
    print(f"\nFetching {datetime.now().year} NCAA {gender_label} Tournament bracket...")

    pos_to_teams, section_to_region, champ_data, year = fetch_bracket(args.gender, no_cache=args.no_cache)

    # Build output path template: insert simulation number before extension
    import os
    base, ext = os.path.splitext(args.output)
    if not ext:
        ext = ".md"

    champion_counts: dict[str, int] = {}

    for i in range(1, args.simulations + 1):
        if args.simulations > 1:
            out_path = f"{base}_{i}{ext}"
            print(f"\nSimulation {i}/{args.simulations} (chaos={args.chaos})...")
        else:
            out_path = args.output
            print(f"Simulating tournament (chaos={args.chaos})...")

        results = simulate_tournament(
            pos_to_teams, section_to_region, champ_data, year, args.gender, args.chaos
        )

        if results.champion:
            print(f"  Champion: {_t(results.champion)}")
            key = _t(results.champion)
            champion_counts[key] = champion_counts.get(key, 0) + 1

        md = format_bracket_md(results)

        with open(out_path, "w", encoding="utf-8") as f:
            f.write(md)
        print(f"  Bracket saved to {out_path}")

    if args.simulations > 1 and champion_counts:
        print(f"\n{'='*50}")
        print(f"SIMULATION SUMMARY — {args.simulations} runs, chaos={args.chaos}")
        print(f"{'='*50}")
        sorted_champs = sorted(champion_counts.items(), key=lambda x: x[1], reverse=True)
        for team, count in sorted_champs:
            pct = count / args.simulations * 100
            bar = "█" * int(pct / 2)
            print(f"  {team:<30} {count:>4}x  {pct:5.1f}%  {bar}")
        print(f"{'='*50}")


if __name__ == "__main__":
    main()
