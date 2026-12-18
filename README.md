# Runway data feed for Latest Touchdown Quick Calc

This repository turns the FAA's 28-day NASR airport data into the runway file the app downloads. A scheduled GitHub job checks every day; when a new FAA cycle starts, it downloads the FAA airport files, builds `docs/rwy.json` (with FAA declared landing distances where published), and GitHub Pages serves it. It's free on a public GitHub repository.

## One-time setup (about 15 minutes)

1. **Create a GitHub account** at github.com if you don't have one. A free account is enough.
2. **Create a new repository** named `ltdp-data`. Make it **Public** (GitHub Pages is free for public repositories; the data is public FAA data).
3. **Upload these files**, keeping the folders: on the new repository's page, click **Add file → Upload files**, and drag in `build_nasr.py`, `README.md`, the `docs` folder and the `.github` folder. Click **Commit changes**.
   - Mac Finder hides folders that start with a dot. Press **Command-Shift-.** (period) in Finder to show `.github`.
4. **Let the job save its results:** Settings → Actions → General → *Workflow permissions* → choose **Read and write permissions** → Save.
5. **Turn on the website:** Settings → Pages → *Build and deployment* → Source: **Deploy from a branch**; Branch: **main**, folder **/docs** → Save.
6. **Run it the first time:** Actions tab → **Update runway data** → **Run workflow**. It takes a minute or two. When it finishes with a green check, `docs/rwy.json` and `docs/meta.json` appear in the repository.
7. **Check the feed:** open `https://<your-github-username>.github.io/ltdp-data/meta.json` in a browser. It should show the current FAA cycle and the airport count.
8. **Point the app at it:** in Xcode, open `DataFeed.swift` and replace `YOUR-GITHUB-USERNAME` with your GitHub username.

## Before each App Store release
Download `docs/rwy.json` from this repository and replace `LTDP/rwy.json` in the Xcode project, so new installs start with current FAA data even before they connect.

## Offline state imagery (run on your Mac, a few times a year)

The app can download one imagery pack per state for offline use. You build the packs on your Mac
with `imagery/build_imagery_packs.py` and upload them to GitHub. Each pack holds a USDA NAIP aerial
image (public domain) of every public-use airport in that state.

1. Install the one library the script needs (once). Open Terminal and type:
   `python3 -m pip install --user pillow`
2. Get the current runway file. Download `docs/rwy.json` from this repository (or from
   `https://YOUR-GITHUB-USERNAME.github.io/ltdp-data/rwy.json`) into the `imagery` folder.
3. Build the packs. In Terminal, go to the `imagery` folder and run:
   `python3 build_imagery_packs.py --data rwy.json --out packs`
   To test with one state first, add `--states CO`. A run for all states downloads a few hundred
   thousand tiles from the USGS server and can take most of a day. Downloaded tiles are kept in
   `packs/tile-cache`, so you can stop with Control-C and run the same command again to pick up
   where it left off. Keep `--workers` at 4 or less; it is a free public server.
4. Upload the packs. On GitHub, open this repository, then **Releases → Draft a new release**.
   Set the tag to `imagery-v1`, title it "Offline imagery", drag in every `.ltdpimg` file from
   `packs`, and click **Publish release**. (Each file must be under 2 GB; states are well under that.)
   When you rebuild later, edit the same release and replace the files.
5. Publish the list. Copy `packs/imagery.json` into this repository's `docs` folder and commit it.
   The app reads this list to show which states can be downloaded and when each was built.
6. In Xcode, `DataFeed.swift` has `imageryBase`. Replace `YOUR-GITHUB-USERNAME` with your GitHub
   username, the same as in `base`.

NAIP is reflown about every two to three years per state, so rebuilding once or twice a year is plenty.
The script never stores Apple, Google or Esri imagery.

## How it behaves
- Runs every day at 09:17 UTC; publishes only when a new 28-day FAA cycle has started.
- Refuses to publish if the FAA files look wrong: missing columns, fewer than 10,000 airports, KCOS, KDEN or KAPA missing, or the runway count changing by more than 5% from the last cycle. The run then shows a red X, GitHub emails you, and the app keeps the previous data.
- GitHub pauses scheduled jobs in repositories with no activity for 60 days. The job's own commits every 28 days should keep it active; if it is ever paused, the Actions tab shows a button to turn it back on.

## Data
FAA National Airspace System Resource (NASR) 28-day subscription, airport CSV files (APT_BASE, APT_RWY, APT_RWY_END), public domain. Only open landing facilities of type "airport" are included (no heliports, seaplane bases or closed fields), and runways shorter than 500 ft are skipped.

To test locally: `python3 build_nasr.py out --cycle 2026-12-24` (add `--zip file.zip` to use a downloaded FAA airport CSV zip).
