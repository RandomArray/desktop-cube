# Desktop Cube

A ridiculous 3D cube that roams across all your screens, flies between them,
teleports, and bends whatever is behind it. Clicks go straight through it,
so you can keep working.

![Cubes roaming across two screens](docs/hero.png)

![Animated demo: flying between screens, teleporting, splitting and exploding](docs/demo.webp)

*These are real renders from the app over an invented desktop.*

## Run (Windows PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python main.py
```

Needs Windows 10 (2004) or later for the full effect, and OpenGL 3.3. Tested on
Windows 11 with Python 3.12.

## It runs itself

There is nothing to set up. Every 14 to 26 seconds the scene changes: a new
behavior, wildness, number of cubes, size and style. In between come special
moves: explosions, teleports, swarms, slams, lightning, fireworks, vortexes and
runs at the corner. Every mode and move gets its turn before any repeats
(`follow` is skipped while the mouse is idle).

## Controls (all optional)

| Do this | To |
| --- | --- |
| Hold **Ctrl** and drag the cube | Grab it and throw it |
| **Ctrl** + double-click | Explode it |
| **Ctrl** + scroll wheel | Resize |
| **Ctrl** + middle-click | Next style |
| **Ctrl** + right-click, or the tray icon | Menu |
| Hold **Ctrl+Shift** | Magnet: every cube orbits the cursor |
| **Ctrl+Alt+T** | Teleport |
| **Ctrl+Alt+M** | Split into a swarm of mini cubes |
| **Ctrl+Alt+S** | Next style |
| **Ctrl+Alt+B** | Explode |
| **Ctrl+Alt+X** | Aim for the corner |
| **Ctrl+Alt+Q** | Quit |

It also reacts to the bare cursor, without taking the mouse from your other apps:

- Swipe through it fast to swat it away.
- Click near it to startle it.
- Rest the cursor on it and it teleports out of your way.

Turn that off with "React to the mouse" in the menu.

## Styles

![All seven styles, plus the ghost trail](docs/styles.png)

- **glass**: refracts the live desktop, with colour fringing
- **neon**: glowing grid with pulses
- **plasma**: flowing colour
- **galaxy**: a window into a small universe
- **hologram**: scanlines, glyphs and glitches
- **disco**: mirror tiles reflecting the desktop
- **negative**: inverts what is behind it (the original idea)

## Tricks

**Teleporting** through portals, usually to another screen:

![A cube entering one portal and another leaving a second](docs/portal.png)

**Splitting** into a swarm (left) and **exploding** into 26 pieces that fly back together (right):

![A swarm and an explosion](docs/swarm.png)

**Hitting the corner**, at last:

![Fireworks after a corner hit](docs/corner.png)

## Behaviors

- `roam`: glides, dashes, orbits, teleports and visits the cursor
- `drift`: floats and bounces
- `gravity`: tumbles along the bottom and hops
- `follow`: chases the cursor
- `shy`: runs from the cursor, and vanishes if cornered

Hitting a corner exactly sets off fireworks. The tray menu keeps score.

## Wildness

`chill`, `wild` or `unhinged` scales speed and effects. Above `chill`, roaming
cubes also slam into the floor, blink through chains of portals, split into swarms and throw lightning at each other.

**Warning:** this app shows bright flashes and fast-changing colours. If you are
sensitive to flashing lights, do not use it.

## Pinning something

To hold one thing still, pick it in the menu or on the command line. The rest
keeps changing. Choose "Automatic" in the menu to let it go again.

```powershell
.venv\Scripts\python main.py --style glass --behavior gravity --count 3 --size 220
```

`--primary-only` keeps it on the main screen.

`--capturable` lets screenshots and recorders see the cube. It is hidden from
them by default, because otherwise it would see itself in its own glass. With
this option, glass, disco and negative use plain colours.

## Notes

- To draw glass, disco and negative, the script reads the patch of screen behind
  each cube. Those pixels go to the graphics card and are never saved or sent.
- Refraction, grabbing and hotkeys are Windows only (refraction needs Windows 10
  2004 or later). Other systems get the tray menu and plain colours; untested.
- If it stutters with several cubes, use fewer or smaller ones.

## License

[MIT](LICENSE)
