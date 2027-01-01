# Little Megasource

One SideStore source with apps from many places. `apps.json` is the source, and GitHub refreshes it every day.

## Use it

In SideStore, open **Sources**, press **+** and paste this:

`https://raw.githubusercontent.com/adoreramenn/LittleMegasource/main/apps.json`

If the daily update stops (GitHub pauses it after 60 days with no activity in the repo), open the **Actions** tab and press **Enable workflow**.

## Add an app

Add an entry to `config.json`. The app list updates by itself after you push.

From another source:

```json
{
  "bundleIdentifier": "com.example.app",
  "from": "https://example.com/apps.json"
}
```

Straight from a GitHub release. This follows new releases as long as the IPA keeps the same file name:

```json
{
  "name": "My App",
  "bundleIdentifier": "com.example.app",
  "developerName": "Me",
  "localizedDescription": "What it does.",
  "iconURL": "https://example.com/icon.png",
  "versions": [
    {"downloadURL": "https://github.com/ME/REPO/releases/latest/download/App.ipa"}
  ]
}
```

If the file name changes with each version, replace `versions` with a repo and a pattern for the file name. This also picks up preview releases:

```json
"repo": "OWNER/NAME",
"asset": "App-[\\d.]+\\.ipa"
```

Add `"repo": "OWNER/NAME"` to an entry to accept downloads only from that GitHub repo. Most entries use this, so nobody else's list can swap in a different file.

To remove an app, delete its entry.
