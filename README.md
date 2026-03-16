# Bracket Buster

A probabilistic NCAA tournament bracket simulator. Generates predicted March Madness brackets using seed-weighted win probabilities with a tunable **chaos factor** — dial in anywhere from pure chalk to pure randomness.

## How It Works

Each game is decided by sampling from a probability distribution derived from the two teams' seeds:

```
P(team1 wins) = seed2 / (seed1 + seed2)
```

A `--chaos` parameter then blends this with a 50/50 coin flip:

- `chaos=0.0` — pure seed logic (#1 seeds win ~94% of the time vs. #16 seeds)
- `chaos=0.5` — half seed-weighted, half random
- `chaos=1.0` — seeds mean nothing, pure coin flip

Live bracket data is fetched from the [ncaa-api](https://github.com/henrygd/ncaa-api) proxy and cached locally to avoid redundant network calls.

## Installation

```bash
git clone https://github.com/roadwarrior99/bracket-buster
cd bracket-buster
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

## Usage

```bash
# Basic — men's bracket with default chaos (0.2)
python bracket_buster.py --gender mens

# Women's bracket, more upsets
python bracket_buster.py --gender womens --chaos 0.4

# Pure chalk bracket (favorites only)
python bracket_buster.py --gender mens --chaos 0.0

# Reproducible bracket with a fixed seed
python bracket_buster.py --gender mens --seed 42

# Run 10 simulations → README_1.md … README_10.md
python bracket_buster.py --gender mens --simulations 10

# Skip local cache and fetch fresh data
python bracket_buster.py --gender mens --no-cache
```

### Evaluating Simulations

After generating a batch of brackets, find which ones had a specific team winning and rank them by path probability:

```bash
python bracket_buster.py --evaluate "Duke" --files "README_*.md"
```

This scores each matching bracket by the joint probability of all 63 game outcomes (computed in log space) and reports which championship paths were most and least likely.

## Options

| Flag | Default | Description |
|---|---|---|
| `--gender` | — | `mens` or `womens` |
| `--chaos` | `0.2` | Chaos factor from `0.0` (chalk) to `1.0` (random) |
| `--seed` | — | Integer random seed for reproducible results |
| `--output` | `README.md` | Output file path |
| `--simulations` | `1` | Number of brackets to generate |
| `--no-cache` | — | Bypass local API cache |
| `--evaluate` | — | Team name to search for across bracket files |
| `--files` | — | Glob pattern for bracket files to evaluate |
