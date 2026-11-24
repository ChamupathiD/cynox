# Third-party software and data

## God's Eye View (the "World" globe)

- Project: https://github.com/bilawalsidhu/gods-eye-view
- Author: Bilawal Sidhu
- License: MIT (Copyright (c) Bilawal Sidhu and contributors)

CYNOX does not copy or redistribute any God's Eye View code. CYNOX Control downloads the project from
GitHub into your own machine (`~/Library/Application Support/CYNOX/gods-eye-view`) at a pinned commit,
installs its locked dependencies with `npm ci` and runs it on localhost only. Its own LICENSE file in
that folder applies to it. "God's Eye View" is a trademark of its owners; CYNOX is not affiliated with
or endorsed by them.

### Data sources used by the globe (their terms apply to you)

- OpenSky Network (flights): free for non-commercial and research use; see opensky-network.org.
- OpenStreetMap (map data, places, roads): ODbL 1.0, attribution (c) OpenStreetMap contributors.
- CelesTrak (satellite orbital elements): please cite CelesTrak (celestrak.org) when you use the data.
- Esri World Imagery (default map imagery): attribution to Esri and its data providers is required; see
  Esri's terms of use.
- Other layers (earthquakes, weather, cameras, launches, and so on) come from their own public providers;
  God's Eye View's README and in-app attributions list them.

Optional keys you add yourself (Cesium ion, Google Maps, and similar) are governed by those providers'
terms and quotas.
