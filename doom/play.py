"""Turn-based Doom for a GitHub profile README.

Every move arrives as a GitHub issue titled ``doom|<action>``. The game is
never saved as a binary: ``state.json`` keeps the seed, the map and the list of
moves, and each run replays them deterministically in ViZDoom before applying
the new one. The resulting frame is written to ``doom/frames/`` and the README
section between the DOOM markers is regenerated.

Usage:
    python doom/play.py <action> [--player NAME]
    python doom/play.py --render-only     # re-render README from current state
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import vizdoom as vzd
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
DOOM_DIR = ROOT / "doom"
STATE_FILE = DOOM_DIR / "state.json"
FRAMES_DIR = DOOM_DIR / "frames"
README = ROOT / "README.md"
REPO = os.environ.get("GITHUB_REPOSITORY", "aziz-alim/aziz-alim")

MAPS = [f"MAP{i:02d}" for i in range(1, 33)]
SKILL = 2  # "Hey, not too rough"

# Buttons, in this order, make up one action vector.
BUTTONS = [
    vzd.Button.MOVE_FORWARD,
    vzd.Button.MOVE_BACKWARD,
    vzd.Button.MOVE_LEFT,
    vzd.Button.MOVE_RIGHT,
    vzd.Button.ATTACK,
    vzd.Button.USE,
    vzd.Button.SPEED,
    vzd.Button.TURN_LEFT_RIGHT_DELTA,
]


def vec(fwd=0, back=0, left=0, right=0, attack=0, use=0, speed=0, turn=0.0):
    return [fwd, back, left, right, attack, use, speed, turn]


IDLE = vec()

# action name -> (label, emoji, list of (vector, tics))
ACTIONS = {
    "forward": ("Forward", "⬆️", [(vec(fwd=1, speed=1), 10), (IDLE, 2)]),
    "back": ("Back", "⬇️", [(vec(back=1, speed=1), 8), (IDLE, 2)]),
    "strafe_left": ("Strafe left", "⏪", [(vec(left=1, speed=1), 8), (IDLE, 2)]),
    "strafe_right": ("Strafe right", "⏩", [(vec(right=1, speed=1), 8), (IDLE, 2)]),
    "turn_left": ("Turn left 45°", "↩️", [(vec(turn=-45.0), 1), (IDLE, 3)]),
    "turn_right": ("Turn right 45°", "↪️", [(vec(turn=45.0), 1), (IDLE, 3)]),
    "fire": ("Fire", "🔫", [(vec(attack=1), 3), (IDLE, 14)]),
    "use": ("Use / open", "🚪", [(vec(use=1), 1), (IDLE, 30)]),
}

# Layout of the control pad in the README.
PAD = [
    ["strafe_left", "forward", "strafe_right"],
    ["turn_left", "back", "turn_right"],
    ["fire", "use"],
]


# --------------------------------------------------------------------------- #
# State
# --------------------------------------------------------------------------- #
def new_state() -> dict:
    return {
        "seed": 1993,
        "map_index": 0,
        "actions": [],
        "frame": 0,
        "total_moves": 0,
        "deaths": 0,
        "levels_cleared": 0,
        "players": {},
        "recent": [],
        "last_event": "A new game has started.",
    }


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return new_state()


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #
def make_game(map_name: str, seed: int) -> vzd.DoomGame:
    pkg = os.path.dirname(vzd.__file__)
    game = vzd.DoomGame()
    game.set_doom_game_path(os.path.join(pkg, "freedoom2.wad"))
    game.set_doom_map(map_name)
    game.set_doom_skill(SKILL)
    game.set_screen_resolution(vzd.ScreenResolution.RES_640X400)
    game.set_screen_format(vzd.ScreenFormat.RGB24)
    game.set_render_hud(True)
    game.set_render_crosshair(True)
    game.set_render_weapon(True)
    game.set_render_decals(True)
    game.set_render_particles(True)
    game.set_render_messages(False)
    game.set_available_buttons(BUTTONS)
    game.set_available_game_variables(
        [vzd.GameVariable.HEALTH, vzd.GameVariable.KILLCOUNT]
    )
    game.set_episode_timeout(0)
    game.set_episode_start_time(1)
    game.set_window_visible(False)
    game.set_sound_enabled(False)
    game.set_mode(vzd.Mode.PLAYER)
    game.set_seed(seed)
    game.init()
    game.new_episode()
    return game


def run_action(game: vzd.DoomGame, name: str) -> None:
    for vector, tics in ACTIONS[name][2]:
        if game.is_episode_finished():
            return
        game.make_action(vector, tics)


def simulate(state: dict, new_action: str | None):
    """Replay the stored moves, optionally apply a new one.

    Returns (game, outcome) where outcome is "alive", "dead" or "exit".
    """
    game = make_game(MAPS[state["map_index"]], state["seed"])
    for name in state["actions"]:
        run_action(game, name)
        if game.is_episode_finished():
            raise RuntimeError("Replay diverged: episode ended during replay")
    if new_action:
        run_action(game, new_action)
    if game.is_player_dead():
        return game, "dead"
    if game.is_episode_finished():
        return game, "exit"
    return game, "alive"


def screenshot(game: vzd.DoomGame) -> Image.Image | None:
    st = game.get_state()
    if st is None or st.screen_buffer is None:
        return None
    return Image.fromarray(st.screen_buffer)


def write_frame(state: dict, img: Image.Image) -> str:
    FRAMES_DIR.mkdir(parents=True, exist_ok=True)
    for old in FRAMES_DIR.glob("frame-*.png"):
        old.unlink()
    state["frame"] += 1
    name = f"frame-{state['frame']:06d}.png"
    img.save(FRAMES_DIR / name, optimize=True)
    return name


def current_frame_name() -> str | None:
    frames = sorted(FRAMES_DIR.glob("frame-*.png"))
    return frames[-1].name if frames else None


# --------------------------------------------------------------------------- #
# README
# --------------------------------------------------------------------------- #
def issue_link(action: str) -> str:
    from urllib.parse import quote

    body = (
        "Just press **Create** — you don't need to write anything.\n\n"
        "A GitHub Action will play your move and update the README in about a minute."
    )
    return (
        f"https://github.com/{REPO}/issues/new"
        f"?title={quote('doom|' + action)}&body={quote(body)}"
    )


def render_readme(state: dict, frame: str, health: int | None, kills: int | None) -> None:
    rows = []
    for row in PAD:
        cells = []
        for a in row:
            label, emoji, _ = ACTIONS[a]
            cells.append(f'<a href="{issue_link(a)}">{emoji} {label}</a>')
        rows.append(" &nbsp;·&nbsp; ".join(cells))
    pad = "<br/>\n".join(rows)

    recent = state["recent"][-5:][::-1]
    recent_md = (
        "\n".join(
            f"| {r['when']} | {ACTIONS[r['action']][1]} {ACTIONS[r['action']][0]} | "
            f"[@{r['player']}](https://github.com/{r['player']}) |"
            for r in recent
        )
        or "| – | – | – |"
    )

    top = sorted(state["players"].items(), key=lambda kv: -kv[1])[:5]
    top_md = ", ".join(f"[@{p}](https://github.com/{p}) ({n})" for p, n in top) or "nobody yet — be the first!"

    stats = (
        f"<b>Map:</b> {MAPS[state['map_index']]} &nbsp;|&nbsp; "
        f"<b>Health:</b> {health if health is not None else '–'} &nbsp;|&nbsp; "
        f"<b>Kills:</b> {kills if kills is not None else '–'} &nbsp;|&nbsp; "
        f"<b>Moves:</b> {state['total_moves']} &nbsp;|&nbsp; "
        f"<b>Deaths:</b> {state['deaths']} &nbsp;|&nbsp; "
        f"<b>Levels cleared:</b> {state['levels_cleared']}"
    )

    section = f"""<!-- DOOM:START -->
### 👹 Let's play DOOM together

<p align="center">
  <img src="doom/frames/{frame}" width="640" alt="Current DOOM frame"/>
</p>

<p align="center">
{pad}
</p>

<p align="center"><sub>{stats}</sub><br/><sub><i>{state['last_event']}</i></sub></p>

Click a move → GitHub opens an issue → press **Create** → a GitHub Action replays the game in
[ViZDoom](https://github.com/Farama-Foundation/ViZDoom), applies your move and commits the new frame.
Everyone plays the **same** game. Runs on [Freedoom](https://freedoom.github.io/).

<details>
<summary>Last moves & top players</summary>

| When (UTC) | Move | Player |
|---|---|---|
{recent_md}

**Top players:** {top_md}

</details>
<!-- DOOM:END -->"""

    text = README.read_text()
    pattern = re.compile(r"<!-- DOOM:START -->.*?<!-- DOOM:END -->", re.S)
    if pattern.search(text):
        text = pattern.sub(lambda _: section, text)
    else:
        text = text.rstrip() + "\n\n---\n\n" + section + "\n"
    README.write_text(text)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", nargs="?")
    ap.add_argument("--player", default="anonymous")
    ap.add_argument("--render-only", action="store_true")
    args = ap.parse_args()

    state = load_state()

    if args.render_only or args.action is None:
        game, _ = simulate(state, None)
        img = screenshot(game)
        frame = current_frame_name() if img is None else write_frame(state, img)
        hp = int(game.get_game_variable(vzd.GameVariable.HEALTH))
        kc = int(game.get_game_variable(vzd.GameVariable.KILLCOUNT))
        game.close()
        save_state(state)
        render_readme(state, frame, hp, kc)
        return 0

    action = args.action.strip().lower()
    if action not in ACTIONS:
        print(f"Unknown action: {action!r}. Valid: {', '.join(ACTIONS)}", file=sys.stderr)
        return 2

    player = re.sub(r"[^A-Za-z0-9-]", "", args.player)[:39] or "anonymous"
    game, outcome = simulate(state, action)
    img = screenshot(game)
    hp = int(game.get_game_variable(vzd.GameVariable.HEALTH))
    kc = int(game.get_game_variable(vzd.GameVariable.KILLCOUNT))
    game.close()

    state["total_moves"] += 1
    state["players"][player] = state["players"].get(player, 0) + 1
    state["recent"] = (state["recent"] + [{
        "when": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "action": action,
        "player": player,
    }])[-20:]

    if outcome == "alive":
        state["actions"].append(action)
        state["last_event"] = f"@{player} chose: {ACTIONS[action][0]}."
    elif outcome == "dead":
        state["deaths"] += 1
        state["actions"] = []
        state["seed"] += 1
        state["last_event"] = f"💀 @{player}'s move got the marine killed. Restarting {MAPS[state['map_index']]}."
    else:  # exit
        state["levels_cleared"] += 1
        state["map_index"] = (state["map_index"] + 1) % len(MAPS)
        state["actions"] = []
        state["last_event"] = f"🏁 @{player} finished the level! On to {MAPS[state['map_index']]}."

    if outcome != "alive" or img is None:
        # Show the start of the next attempt / level.
        game, _ = simulate(state, None)
        img = screenshot(game)
        hp = int(game.get_game_variable(vzd.GameVariable.HEALTH))
        kc = int(game.get_game_variable(vzd.GameVariable.KILLCOUNT))
        game.close()

    frame = write_frame(state, img)
    save_state(state)
    render_readme(state, frame, hp, kc)
    print(f"{outcome}: {state['last_event']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
