<p align="center">
  <img src="custom_components/vacuum_room_queue/brand/icon.png" width="96" alt="Vacuum Room Queue logo">
</p>

# Vacuum Room Queue

[![Marketplace](https://img.shields.io/badge/Marketplace-Default-41BDF5.svg)](https://hacs.xyz/docs/marketplace/)
[![GitHub release](https://img.shields.io/github/v/release/olli-dot-dev/ha-vacuum-room-queue)](https://github.com/olli-dot-dev/ha-vacuum-room-queue/releases)
![Maintenance](https://img.shields.io/maintenance/yes/2026.svg)

**English** · [Deutsch](README.de.md)

A Home Assistant integration with its own dashboard card: set the order in which your
robot vacuum cleans the rooms by **drag & drop** – and **change it at any time, remove
or add rooms, even while it is already cleaning**.

See [CHANGELOG.md](CHANGELOG.md) for release notes.

<p align="center">
  <img src="assets/screenshot.png" width="420" alt="Vacuum Room Queue card">
</p>

## How it works

The integration gives the vacuum **one room at a time**. As soon as the vacuum reports
that it is done with it (it changes from `cleaning` to `returning`, `docked` or `idle`),
the next room of the queue is sent – so the vacuum drives straight on instead of going
back to its dock first. Because the queue lives in Home Assistant and not in the
vacuum, every change takes effect from the next room on.

- **Rooms more than once:** a room may be in the queue any number of times, right after
  each other or later again; it is cleaned that many times.
- **The room being cleaned** can be skipped (⏭ or ✕); the vacuum goes on with the next
  room right away, or back to its dock.
- **Pause / resume** work from the card, the vendor app or the vacuum itself – the
  integration follows the vacuum's state.
- **Stop** in the card sends the vacuum home; the current room goes back to the front
  of the queue. What happens on a stop from elsewhere: see [Stopping](#stopping).
- **Errors:** if the vacuum reports an error or does not start cleaning after the
  command (default: 10 minutes, configurable in the options – docks that wash the mops
  first need a few minutes), the card shows it; "Retry" sends the same room again. If
  the vacuum does start after all, the error goes away by itself.
- Short dropouts of the vacuum (`unavailable`/`unknown`) are ignored; only its next real
  state counts.
- The queue survives a restart of Home Assistant.

### Stopping

| How | Result |
| --- | --- |
| Card: **Stop** | ✅ vacuum goes home, current room back to the front |
| Vendor app: **pause** first, then **dock** | ✅ run ends, room stays in the queue |
| Home Assistant: tile card, automation, voice (`vacuum.stop`, `vacuum.return_to_base`) | ✅ same as Stop in the card |
| Vendor app: **stop** or **dock** while it is cleaning | ⚠️ looks like "room done" – the next room is sent |

Home Assistant can't tell the last case apart: the vacuum reports exactly what it
reports after a finished room. To cancel from the app, pause first and then send it
home – or clear the queue beforehand.

## Requirements

- Home Assistant **2026.10** or newer
- A robot vacuum that either
  - supports **native area cleaning** (`vacuum.clean_area`, e.g. many Roborock, Dreame
    and Ecovacs integrations in current versions) – then map its segments to Home
    Assistant areas once (*vacuum entity → settings → map areas to segments*), or
  - can be sent to a single room by a **script** (see below).

**Tested** with a Eureka vacuum with mop-washing dock via **Valetudo** (MQTT, native
area cleaning), Home Assistant 2026.11:

- Before the first room the dock washes the mops for almost **3 minutes**; only then
  does the vacuum report `cleaning`. That's why the integration waits 10 minutes by
  default before it reports "did not start" (configurable).
- Changing rooms – including the same room twice in a row – after about **8 seconds**,
  without a detour to the dock.
- Valetudo briefly reports `idle` on the next room, and `idle` then `returning` on
  "stop"; the integration handles both.
- Valetudo's "wash the mops every X m²" counts per cleaning job – and every room is a
  job of its own, so without the [stop at the dock](#options) the mops are never
  washed during a run (seen: 43 m² without a wash at a 25 m² setting).
- A mop wash in the middle of a room shows as `paused` for about a second, then
  `returning`, `docked` while the station washes, and `cleaning` again for the same
  room; the integration waits for it.
- Rooms sent while the station washes the mops after docking are silently ignored;
  while it dries them they are taken.

## Installation

### Marketplace (Home Assistant 2026.11 and newer)

Since 2026.11, HACS is built into Home Assistant as the **Marketplace**.

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=olli-dot-dev&repository=ha-vacuum-room-queue&category=integration)

Vacuum Room Queue is in the Marketplace's default list, so you don't have to add a
repository. Click the badge above, or:

1. Go to **Settings → Marketplace**
2. Search for **Vacuum Room Queue**, open it and click **Install**

Usually no restart is needed; if Home Assistant asks for one under
**Settings → System → Repairs**, restart once.

On Home Assistant 2026.10 with HACS: open **HACS**, search for **Vacuum Room Queue**,
download, restart.

### Manual

Copy `custom_components/vacuum_room_queue` into your `config` directory and restart.

You don't need to install the card separately: the integration serves it and adds it
as a dashboard resource automatically. If the dashboard shows "Configuration error"
right after the setup, reload the browser page (or the app) once.

## Setup

**Settings → Devices & services → Add integration → Vacuum Room Queue**

1. Choose the vacuum
2. Rooms: if the vacuum can go to single areas by itself (native area cleaning), you can
   optionally limit and order the rooms (empty = all mapped areas). If it can't, you
   choose a script and the rooms (see [Script method](#script-method)).

The setup picks the method itself; it can be changed later in the integration's
options.

Each vacuum gets a sensor `sensor.<vacuum>_room_queue` with the status (`idle`,
`running`, `paused`, `error`). Name and entity ID follow Home Assistant's own rules: the
name is in your language, the entity ID in the system language for languages with Latin
script (e.g. `sensor.<vacuum>_raumreihenfolge` in German) and in English otherwise (e.g.
Russian). Attributes:

| Attribute | Content |
| --- | --- |
| `current_area` | room being cleaned |
| `queue` | waiting rooms (area IDs, repeats possible) |
| `done` | rooms finished in this run |
| `history` | this run and the previous one, with start and finish times |
| `last_cleaned` | per area the time it was last finished by the integration |
| `rooms` | rooms that can be added |
| `rooms_hint` | why there are no rooms (`no_mapping`, `no_rooms`), or empty |
| `error` | `vacuum_error`, `did_not_start`, `command_failed`, or empty |
| `room_started` | when the current room was sent to the vacuum (moved on by pauses) |
| `durations` | how long each room usually takes, in seconds (see [Estimated finish](#estimated-finish)) |
| `estimated_finish` | when the queue will be done, while the vacuum is cleaning |
| `waiting_to_resume` | `true` while a room left for the dock (mop wash) waits for the vacuum to go on (see [Options](#options)) |
| `docking` | `true` during a stop at the dock between two rooms (see [Options](#options)) |
| `area_since_dock` | m² cleaned since the vacuum was last at the dock (with an area sensor) |
| `vacuum_entity_id` | the vacuum |

### Estimated finish

The integration measures how long each room takes, from sending it to the vacuum
until it is done – driving there and the mop wash before the start included, pauses
not. The typical time of a room is the median of its last 5 runs, so a single odd run
(a closed door, mopping instead of vacuuming) counts little. Rooms done in less than a
minute are no measurement. A room that was never measured counts like a typical room
of this vacuum.

From that, a second sensor `sensor.<vacuum>_estimated_finish` (a timestamp) says when
the whole queue will be done, e.g. for a notification shortly before. It has a value
only while the vacuum is cleaning; while paused or idle it is unknown. A room that
takes longer than usual is assumed done any moment, so the estimate then moves on
minute by minute. The first run has no estimate yet – it appears once a room has been
cleaned through the integration.

### Options

*Vacuum Room Queue → Configure*: method (directly or script), the rooms offered and the
**wait for the start** (1–60 minutes, default 10). Docks that wash or dry the mops
before the vacuum leaves need a few minutes for that.

**Room done too early** (0–95 %, default 60 %): docks that wash the mops in the middle
of a large room make the vacuum report `returning`/`docked` – exactly what it reports
after a finished room. So if the vacuum leaves a room after less than this share of
its usual time (see [Estimated finish](#estimated-finish)), the next room waits: the
card shows "Left early – waiting whether the vacuum goes on here". If the vacuum
cleans again within the wait for the start, it simply goes on with the room (the wash
does not count as time in the room). If not, the room counts as done when it left,
and the next room is sent – the vacuum then starts from the dock instead of driving
on directly. This needs at least 2 measured runs of the room; 0 turns it off.

**Mop wash in the middle of a room** is also recognised without measured runs: if the
vacuum pauses *by itself* and heads for the dock within 15 seconds (Valetudo/Dreame:
`paused` for a second, then `returning`), the room stays current and the queue waits
the same way. If the vacuum does not go on within the wait for the start, the run
ends and the room goes back to the front of the queue. A pause from the card or from
Home Assistant is never taken for such a wash.

**Stop at the dock every** (0–500 m², default 0 = off) with the **cleaned area sensor**
and optionally the **station status sensor**: many robots wash their mops "every
X m²" only within one cleaning job, and here every room is a job of its own – so they
never wash during a run. With this option the integration adds up the area of the
rooms (from the vacuum's area sensor, Valetudo: *Current statistics area*) and, once
the set area is reached, lets the vacuum go to the dock before the next room (sending
it home if it doesn't go by itself). At the dock it waits until the station sensor
(Valetudo: *Dock status*) no longer reports `cleaning`, `washing`, `emptying` …
– a vacuum ignores rooms sent while its station washes – or, without that sensor,
7 minutes. The card shows "At the dock" with a skip button. Every visit at the dock,
also a mop wash in the middle of a room, starts the count again. Set it to at most the
wash interval in the vacuum's app. Both sensors are suggested from the vacuum's device.

### Rooms not mapped yet?

For native area cleaning the vacuum has to know which of its segments belongs to which
Home Assistant area. If that mapping is missing, the setup doesn't create an empty
entry but shows what to do. Map the segments and choose "Check again", or use the
script method instead.

**The segments only have numbers** ("1", "2", "Room 3" …)? That happens when the rooms
have no names in the vacuum's app yet, e.g. with **Valetudo**. Home Assistant's mapping
dialog then shows only these numbers and no map. So name the rooms in the app first –
in Valetudo's web interface under *map → edit segments*. After that the names show up
when mapping.

If the mapping gets lost later, e.g. because the map was recreated in the vacuum, the
card shows a hint with a button to the vacuum instead of the rooms.

## Card

1. Dashboard → ✏️ **Edit** → **+** in the section
2. Switch to the **"By card"** tab at the top – the card is not suggested under "By
   entity" – and search for **"Vacuum Room"**
3. Tap **Vacuum Room Queue**: the room queue is already selected (with several vacuums,
   pick the right one here), the title is optional, the live preview is on the right →
   **Save**

Or in YAML:

```yaml
type: custom:vacuum-room-queue-card
entity: sensor.robi_room_queue
title: Vacuum   # optional
hide_vacuum_status: false   # optional, true hides battery and fan speed
status_entities:            # optional, more chips in the status row
  - sensor.robi_cleaned_area
  - entity: sensor.robi_main_brush
    name: Brush             # optional label in front of the value
overdue_after_days: 7       # optional, colours rooms not cleaned for that long
```

- The **status row** below the title shows the battery (from the battery sensor of the
  vacuum's device, otherwise its `battery_level` attribute; red at 20 % and below) and
  the fan speed, followed by the `status_entities`. Tap a chip → details of that entity
- While the vacuum is cleaning, the line below the title says when it will be done
  ("Cleaning · done around 14:10"). Each waiting room shows how long it usually takes
  ("≈ 12 min"), the room being cleaned how much of that is left

- Tap rooms under "Add room" → they go to the end of the queue. Each room shows when
  it was last cleaned ("yesterday", "3 wk. ago"; the exact time as tooltip). Only rooms
  the integration finished count – not skipped rooms, not cleanings started from the
  vendor app (see [Last cleaned](#last-cleaned) for the steps)
- With `overdue_after_days` the rooms under "Add room" are coloured by their last
  cleaning: slightly orange from 75 % of that time on (at 7 days: after a good 5 days),
  red once it is over. The number applies to all rooms of the card and only changes the
  display. Rooms never cleaned ("Never") stay uncoloured; empty or 0 = off
- Drag the handle ⠿ → change the order (mouse and touch); or focus the handle and use
  the arrow keys ↑/↓
- ↻ (clean again) puts the same room into the queue once more, right after it – also
  for the room being cleaned. That way a room can be vacuumed or mopped several times;
  whether it vacuums or mops is set on the vacuum
- ✕ removes this one entry
- **Done** lists the rooms of this run with their time, below it in small print the
  **last run**. A new run starts with Start from idle, or with "Clear" while nothing is
  running.

### Last cleaned

The browser words the age in the language of the user profile:

| Age | Shown as |
| --- | --- |
| under 1 minute | "now" |
| 1–59 minutes | "1 min. ago" … "59 min. ago" |
| from 1 hour, as long as it was **today** or less than 12 hours ago | "1 hr. ago" … "23 hr. ago" (rounded: from 90 minutes "2 hr. ago") |
| otherwise by **calendar days**, up to 13 | "yesterday", "3 days ago" … "13 days ago" |
| 14–59 days | "2 wk. ago" … "8 wk. ago" (rounded: 14–17 days = 2 wk., 18–24 = 3 …) |
| from 60 days | "2 mo. ago", "3 mo. ago" … (days ÷ 30, rounded; no years) |

The 12-hour rule keeps a cleaning at 11 pm from showing as "yesterday" at 1 am already
(it shows "2 hr. ago"). Room never finished by the integration: "Never".

## Services

All services take the sensor **or** the vacuum as `entity_id`.

| Service | Effect |
| --- | --- |
| `vacuum_room_queue.set_queue` | Replace the waiting rooms (`areas`: list of area IDs, repeats allowed) |
| `vacuum_room_queue.add_area` | Add a room, also once more (`area_id`, optional `position`, 0 = next) |
| `vacuum_room_queue.remove_area` | With `position` remove only that entry, otherwise all entries of the room (and skip it if it is being cleaned) |
| `vacuum_room_queue.start` | Start, resume, or retry after an error; optional `areas` |
| `vacuum_room_queue.pause` | Pause |
| `vacuum_room_queue.skip` | Skip the current room |
| `vacuum_room_queue.stop` | Back to the dock; current room back into the queue |
| `vacuum_room_queue.clear` | Remove all waiting rooms |

Example automation "When everyone has left: kitchen twice, then hallway":

```yaml
action: vacuum_room_queue.start
data:
  entity_id: vacuum.robi
  areas: [kitchen, kitchen, hallway]
```

## Script method

For vacuums without native area cleaning. The script is started once per room with the
variables `area_id`, `area_name` and `vacuum_entity_id` and must send the vacuum to
**exactly that one room**. Example for a Roborock using segment IDs:

```yaml
script:
  clean_room:
    alias: Clean one room
    fields:
      area_id: {}
      vacuum_entity_id: {}
    variables:
      segments:
        kitchen: 16
        living_room: 17
        hallway: 18
    sequence:
      - action: vacuum.send_command
        target:
          entity_id: "{{ vacuum_entity_id }}"
        data:
          command: app_segment_clean
          params:
            - segments: "{{ [segments[area_id]] }}"
              repeat: 1
```

## Limitations

- The integration detects "room done" from the vacuum's state changes. A vacuum that
  reports no state of its own between two rooms (stays on `cleaning` throughout) hides
  the end of a room – with vacuums that get only one room per command that's practically
  never the case.
- Stop or dock **from the vendor app** during a run is taken for "room done" (see
  [Stopping](#stopping)).
- Washing the mops **in the middle of a room** is recognised by a short pause of the
  vacuum on its own (checked with Valetudo/Dreame) or by the room's usual time (see
  [Options](#options)). A vacuum that goes straight from `cleaning` to `returning`
  late in the room looks like a finished room. A restart of Home Assistant during such
  a wash, or during a stop at the dock, ends the run; the room goes back to the front
  of the queue.
- Suction power, mopping etc. are still set on the vacuum or its entities; the
  integration only takes care of the order.

## Languages

English, German, Dutch, French, Spanish, Polish and Russian – for setup, options,
services and messages (`translations/`) as well as for the card (`card_translations/`).
The card follows the language of the user profile; for other languages it shows up in
English.

A new language needs two files: `translations/<lang>.json` (template: `strings.json`)
and `card_translations/<lang>.json` (template: `en.json`). A test checks that every
language has all strings and the same placeholders. Corrections and new languages are
welcome as pull requests.

## Development

```bash
uv sync
uv run pytest
uv run ruff check . && uv run mypy
```

- `dev/index.html` – try the card without Home Assistant (serve the repo root with
  `python3 -m http.server`, then open `/dev/index.html`); a fake `hass` plays the
  services, including a sample run from yesterday for the history. Add `?lang=fr` etc.
  to see the card in another language.
- `dev/brand/` – source of the integration icon (`icon.svg`); `render.py` writes
  `brand/icon.png` and `icon@2x.png` (needs Playwright).
- `dev/fake_vacuum/` – a fake vacuum with area cleaning for a test instance
  (`vacuum: [{platform: fake_vacuum}]`), 70–150 s per room. `vacuum.send_command` with
  `command: wash_mops` plays a mop wash in the middle of a room like Valetudo does
  (`paused`, `returning`, `docked`). It also keeps `sensor.fake_robi_area` and
  `sensor.fake_robi_dock_status` and ignores rooms while its station washes, to try
  the stop at the dock. Not shipped.

## Thanks

The idea for this integration came from Dominik (I hope I remember the name
correctly), who told me about it at the **Home Assistant Community Day 2026**. Without
him, Vacuum Room Queue would not exist – thank you very much! Dominik, if you read
this: I'd love to hear from you, just open an issue or drop me a message.
