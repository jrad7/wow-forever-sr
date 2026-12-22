# Forever Blastin soft reserves

A small website that suggests which raid drops to soft-reserve in Barrow Deeps, Hyjal Summit and Onyxia's Lair. It scores every drop:

`chance the boss dies × drop chance × upgrade over current gear × (win chance with a reserve − win chance without)`

- **Gear** comes from the Blizzard armory (a link, or "First Last" for US characters). Equipped gear only, as of the last logout.
- **Rankings and drop chances** come from Wowhead's WoW Forever guides and tooltips.
- **Competition** comes from a softres.it link, its CSV export, or pasted `Player - Item` lines.
- **Members** pick their name from the guild roster (level 60 characters only), which is read from the Blizzard armory and refreshed hourly.
- **Raid settings** (raid, boss chances, reserves each, SR list) come from `guild.json`, so they survive restarts and sleep. Visitors can
  try other settings for themselves, and *Copy link with these raid settings* shares a one-off variation.

## Change the raid settings

On the dashboard's Soft reserves tab, set up the raid and press **Publish these raid settings to the guild site**. It commits `guild.json` and
pushes, and the host redeploys. From another device, edit `guild.json` on GitHub instead. If the SR list is a softres.it link it is read
live, so it only needs publishing once per raid.

Python standard library only, no database, no accounts. Nothing visitors enter is stored on the server; their settings stay in their browser.

## Run it locally

    HOST=127.0.0.1 PORT=8000 python3 -m srsite.server     # then open http://localhost:8000
    python3 -m unittest discover -s tests

## Deploy on Render

1. In the Render dashboard choose **New > Blueprint** and connect this repository. If it isn't listed, give Render access to it on GitHub.
2. Pick the branch, review the changes and click **Deploy Blueprint**. `render.yaml` sets up one free web service.
3. Open the service's log and look for `loot tables ready`. `WARNING: Wowhead lookup failed` means Wowhead is refusing Render's
   servers. Then look up a character on the site to check that the Blizzard armory answers too.

Free services sleep after 15 minutes without visitors and take about a minute to wake. The Wowhead cache is lost each time, so
the first lookups after waking are slower.

## Limits

- Upgrade sizes are most reliable for warlocks, whose Wowhead guides publish simulated gains. Other specs blend Wowhead's ratings with
  approximate stat weights (`SPECS` in `srsite/srplan.py`). Specs whose guides don't rate raid drops yet are scored on stats alone.
- Procs, set bonuses and hit caps aren't modelled.
- Requests are limited per visitor, and outgoing lookups are capped for the whole site (`PER_MIN`, `FETCHES_PER_MIN`).

`srsite/srplan.py` and `srsite/webdata.py` are copied from a private dashboard project, so make lasting changes to them there.

Not affiliated with Blizzard, Wowhead or softres.it.
