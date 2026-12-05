import gzip
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

SOURCES = [
    "https://xmltvfr.fr/xmltv/xmltv_fr.xml.gz",
    "https://i.mjh.nz/PlutoTV/fr.xml.gz",
]

def download_epg(url):
    print(f"Downloading: {url}")
    request = urllib.request.Request(
        url, headers={"User-Agent": "EPG-France/1.0"}
    )

    with urllib.request.urlopen(request, timeout=180) as response:
        data = response.read()

    if data.startswith(b"\x1f\x8b"):
        data = gzip.decompress(data)

    root = ET.fromstring(data)

    if root.tag != "tv":
        raise ValueError("Invalid XMLTV file")

    if not root.findall("channel"):
        raise ValueError("No channels found")

    if not root.findall("programme"):
        raise ValueError("No programmes found")

    return root


roots = [download_epg(url) for url in SOURCES]

merged = ET.Element(
    "tv", {"generator-info-name": "EPG France"}
)

channel_ids = set()

for root in roots:
    for channel in root.findall("channel"):
        channel_id = channel.get("id")

        if channel_id and channel_id not in channel_ids:
            merged.append(channel)
            channel_ids.add(channel_id)

previous_ids = set()
programme_count = 0

for root in roots:
    current_ids = set()

    for programme in root.findall("programme"):
        channel_id = programme.get("channel")

        if channel_id in previous_ids:
            continue

        if channel_id in channel_ids:
            merged.append(programme)
            current_ids.add(channel_id)
            programme_count += 1

    previous_ids.update(current_ids)

# Alias TV5Monde France Belgique Suisse Monaco
from copy import deepcopy

source_id = "TV5Monde.fr"
alias_id = "TV5MondeFranceBelgiumSwitzerlandMonaco.fr@SD"

source_channel = merged.find(f"channel[@id='{source_id}']")
source_programmes = merged.findall(
    f"programme[@channel='{source_id}']"
)

if alias_id not in channel_ids and source_channel is not None and source_programmes:
    alias_channel = deepcopy(source_channel)
    alias_channel.set("id", alias_id)
    alias_channel.find("display-name").text = "TV5Monde France Belgium Switzerland Monaco"
    merged.insert(len(merged.findall("channel")), alias_channel)
    channel_ids.add(alias_id)

    for programme in source_programmes:
        alias_programme = deepcopy(programme)
        alias_programme.set("channel", alias_id)
        merged.append(alias_programme)
        programme_count += 1

    print(f"TV5Monde alias added: {len(source_programmes)} programmes")

# Alias Histoire TV

source_id = "Histoire.fr"
alias_id = "HistoireTV.fr@SD"

source_channel = merged.find(f"channel[@id='{source_id}']")
source_programmes = merged.findall(
    f"programme[@channel='{source_id}']"
)

if alias_id not in channel_ids and source_channel is not None and source_programmes:
    alias_channel = deepcopy(source_channel)
    alias_channel.set("id", alias_id)
    alias_channel.find("display-name").text = "Histoire TV"
    merged.insert(len(merged.findall("channel")), alias_channel)
    channel_ids.add(alias_id)

    for programme in source_programmes:
        alias_programme = deepcopy(programme)
        alias_programme.set("channel", alias_id)
        merged.append(alias_programme)
        programme_count += 1

    print(f"Histoire TV alias added: {len(source_programmes)} programmes")

output = Path("public")
output.mkdir(exist_ok=True)

xml_data = ET.tostring(
    merged, encoding="utf-8", xml_declaration=True
)

(output / "epg_fr_unifie.xml").write_bytes(xml_data)

with gzip.open(
    output / "epg_fr_unifie.xml.gz", "wb"
) as file:
    file.write(xml_data)

print(f"Channels: {len(channel_ids)}")
print(f"Programmes: {programme_count}")
print("EPG successfully generated.")
