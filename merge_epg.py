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


def extend_pluto_epg(root):
    import json
    import hashlib
    import time
    import re
    import unicodedata
    import urllib.parse
    from datetime import datetime, timedelta, timezone

    channels = {
        "60925a44f0350600075a1fdc": "Animaux",
        "611e7811eb9daf000764cbfd": "Aventure",
        "62f3e0522443200008c567d7": "French Collection",
        "611e771e2f5f180007002224": "Histoire",
        "680291e38e1ff89c2427aefd": "Voyages & Saveurs",
    }

    now = datetime.now(timezone.utc)
    midnight = now.replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    brasilia = timezone(timedelta(hours=-3))

    def clean(value):
        if isinstance(value, str):
            return " ".join(value.split())
        return ""

    def normal(value):
        value = unicodedata.normalize(
            "NFKD", clean(value).casefold()
        )
        value = "".join(
            c for c in value
            if not unicodedata.combining(c)
        )
        return re.sub(r"[\W_]+", " ", value).strip()

    def iso(dt):
        return dt.isoformat(
            timespec="milliseconds"
        ).replace("+00:00", "Z")

    def parse_api(value):
        return datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

    def parse_xml(value):
        return datetime.strptime(
            value, "%Y%m%d%H%M%S %z"
        )

    def local(dt):
        return dt.astimezone(brasilia).strftime(
            "%d/%m/%Y %H:%M:%S"
        )

    def hours(delta):
        return round(delta.total_seconds() / 3600, 2)

    def download(url):
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "EPG-France/1.0"}
        )
        with urllib.request.urlopen(
            request, timeout=40
        ) as response:
            data = response.read()

        if data.startswith(b"\x1f\x8b"):
            data = gzip.decompress(data)

        return data

    def placeholder(title, desc, duration, name):
        t = normal(title).replace("pluto tv", "").strip()
        d = normal(desc)
        n = normal(name)

        return (
            not t
            or "no info available" in d
            or "no information available" in d
            or (
                duration >= 6
                and t == n
            )
        )

    def coverage(records):
        intervals = sorted(
            (r["start"], r["stop"])
            for r in records
            if r["stop"] > now
        )

        cursor = now

        for start, stop in intervals:
            if start > cursor:
                break
            cursor = max(cursor, stop)

        latest = max(
            (stop for start, stop in intervals),
            default=now
        )

        return (
            hours(cursor - now),
            hours(latest - now),
            cursor
        )

    def get_api(cid, start, stop):
        params = urllib.parse.urlencode({
            "start": iso(start),
            "stop": iso(stop),
        })

        url = (
            "https://api.pluto.tv/v2/channels/"
            + cid + "?" + params
        )

        data = json.loads(download(url))
        records = []
        excluded = 0

        for p in data.get("timelines", []):
            try:
                a = parse_api(p["start"])
                b = parse_api(p["stop"])
            except (KeyError, TypeError, ValueError):
                continue

            if b <= now or b <= a:
                continue

            ep = p.get("episode") or {}

            if not isinstance(ep, dict):
                ep = {}

            title = clean(p.get("title"))
            subtitle = clean(ep.get("name"))
            desc = clean(ep.get("description"))
            alternative = clean(p.get("description"))

            if not desc:
                desc = alternative

            if placeholder(
                title, desc, hours(b - a),
                channels[cid]
            ):
                excluded += 1
                continue

            records.append({
                "start": a,
                "stop": b,
                "title": title,
                "subtitle": subtitle,
                "desc": desc,
                "alternative_desc": alternative,
                "episode_id": clean(ep.get("_id") or ep.get("id")),
            })

        return records, excluded

    def title_forms(r):
        return {
            normal(r["title"]),
            normal(r["title"] + " " + r["subtitle"])
        } - {""}

    def extend_xml(cid, current, api, matt_end):
        # Append only, never replace an original record.
        if not current or matt_end <= now:
            return 0, "No continuous Matt coverage"
        if not any(c.get("id") == cid for c in root.findall("channel")):
            return 0, "Channel definition missing"

        original = []
        for node in root.findall("programme"):
            if node.get("channel") != cid:
                continue
            try:
                a = parse_xml(node.get("start"))
                b = parse_xml(node.get("stop"))
            except (ValueError, TypeError):
                return 0, "Invalid original XML date"
            if b <= a:
                return 0, "Invalid original interval"
            original.append((a, b))

        if not original or max(b for a, b in original) != matt_end:
            return 0, "Original records extend beyond specific coverage"

        future = sorted((max(a, now), b) for a, b in original if b > now)
        cursor = now
        for a, b in future:
            if a != cursor:
                return 0, "Original schedule contains a gap or overlap"
            cursor = b

        # Require all overlapping original programmes to have matching titles
        # and both timestamps within the comparison tolerance.
        used = set()
        for m in current:
            matches = [
                i for i, r in enumerate(api)
                if i not in used
                and abs((max(m["start"], now) -
                         max(r["start"], now)).total_seconds()) <= 60
                and abs((m["stop"] - r["stop"]).total_seconds()) <= 60
                and title_forms(m) & title_forms(r)
            ]
            if len(matches) != 1:
                return 0, "Original schedule not uniquely confirmed by API"
            used.add(matches[0])

        extra = sorted(
            (r for r in api if r["stop"] > matt_end),
            key=lambda r: (r["start"], r["stop"])
        )
        cursor = matt_end
        pending = []

        for r in extra:
            a, b = r["start"], r["stop"]
            if a != cursor or b <= a or a.microsecond or b.microsecond:
                return 0, "Additional schedule contains a gap, overlap or fractional seconds"
            node = ET.Element("programme", {
                "channel": cid,
                "start": a.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S +0000"),
                "stop": b.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S +0000"),
            })
            ET.SubElement(node, "title").text = r["title"]
            if r["subtitle"]:
                ET.SubElement(node, "sub-title").text = r["subtitle"]
            if r["desc"]:
                ET.SubElement(node, "desc").text = r["desc"]
            pending.append(node)
            cursor = b

        if not pending:
            return 0, "No additional programmes"

        root.extend(pending)
        return len(pending), "Continuous extension ends: " + local(cursor)




    def fingerprint(nodes):
        h = hashlib.sha256()
        for node in nodes:
            data = ET.tostring(node, encoding="utf-8")
            h.update(len(data).to_bytes(8, "big"))
            h.update(data)
        return h.hexdigest()

    print("PLUTO TV - OPTIONAL EPG EXTENSION")
    print("Test time (Brasilia):", local(now))
    original_count = len(root)
    original_hash = fingerprint(root)
    original_attributes = dict(root.attrib)
    channel_nodes = root.findall("channel")
    channel_ids = [node.get("id") for node in channel_nodes]
    original_programmes = len(root.findall("programme"))
    assert len(set(channel_ids)) == len(channel_ids), "Duplicate channel IDs"
    assert all(channel_ids), "Empty channel ID"
    for alias in ("TV5MondeFranceBelgiumSwitzerlandMonaco.fr@SD", "HistoireTV.fr@SD"):
        node = root.find(f"channel[@id='{alias}']")
        assert node is not None, f"Missing alias: {alias}"
        count = sum(p.get("channel") == alias for p in root.findall("programme"))
        assert count > 0, f"Alias has no programmes: {alias}"
        print("ALIAS PRESERVED:", alias, node.findtext("display-name"), count)
    print("Original channels:", len(channel_ids))
    print("Original programmes:", original_programmes)

    matt = {cid: [] for cid in channels}

    for p in root.findall("programme"):
        cid = p.get("channel")

        if cid not in channels:
            continue

        try:
            start = parse_xml(p.get("start"))
            stop = parse_xml(p.get("stop"))
        except (TypeError, ValueError):
            continue

        if stop <= now or stop <= start:
            continue

        title = clean(p.findtext("title"))
        subtitle = clean(p.findtext("sub-title"))
        desc = clean(p.findtext("desc"))

        if placeholder(
            title, desc, hours(stop - start),
            channels[cid]
        ):
            continue

        matt[cid].append({
            "start": start,
            "stop": stop,
            "title": title,
            "subtitle": subtitle,
            "desc": desc,
            "episode_id": clean(p.findtext(
                "episode-num[@system='pluto']"
            )),
        })


    added_total = 0
    extended_count = 0
    for cid, name in channels.items():
        print("\nCHANNEL:", name)
        current = matt[cid]
        before, _, matt_end = coverage(current)
        print("Original continuous hours:", before)
        options = []
        for label, start, stop in [
            ("Original method", now, now + timedelta(hours=72)),
            ("IPTV-org method", midnight, midnight + timedelta(days=4) - timedelta(milliseconds=1)),
        ]:
            try:
                records, excluded = get_api(cid, start, stop)
                duration, horizon, _ = coverage(records)
                print(label, "| Specific:", len(records), "| Excluded:", excluded,
                      "| Continuous hours:", duration)
                options.append((duration, label, records))
            except Exception as error:
                print("API ERROR:", label, type(error).__name__, str(error))
            finally:
                time.sleep(1)
        added = 0
        for duration, label, records in sorted(options, key=lambda x: x[0], reverse=True):
            if duration <= before:
                continue
            try:
                added, message = extend_xml(cid, current, records, matt_end)
            except Exception as error:
                print("EXTENSION ERROR:", type(error).__name__, str(error))
                continue
            print("EXTENSION:", label, "| Added:", added, "|", message)
            if added:
                break
        added_total += added
        extended_count += bool(added)
        after_records = []
        for node in root.findall("programme"):
            if node.get("channel") == cid:
                try:
                    a, b = parse_xml(node.get("start")), parse_xml(node.get("stop"))
                except (ValueError, TypeError):
                    continue
                if b > a and not placeholder(node.findtext("title"), node.findtext("desc"), hours(b-a), name):
                    after_records.append({"start": a, "stop": b})
        after, _, _ = coverage(after_records)
        print("RESULT:", name, "| Before:", before, "h | After:", after,
              "h | Added:", added)

    # Prove that every original child, including all attributes, texts and metadata,
    # survives in its original order. Only new programme elements may follow.
    assert len(root) == original_count + added_total
    assert fingerprint(root[:original_count]) == original_hash
    assert dict(root.attrib) == original_attributes
    assert all(n.tag == "programme" and n.get("channel") in channels for n in root[original_count:])
    assert len(root.findall("channel")) == len(channel_ids)
    assert len(root.findall("programme")) == original_programmes + added_total
    print("Original XML elements unchanged: YES")
    print("Total added programmes:", added_total)
    print("Channels extended:", extended_count, "/ 5")


    return added_total


def add_tv_monaco(root, channel_ids):
    """Import only TV Monaco from the larger XML TV Fr guide."""
    import io
    import re
    from datetime import datetime, timezone

    target_id = "TVMonaco.mc@SD"
    urls = (
        "https://xmltvfr.fr/xmltv/xmltv.xml.gz",
        "https://xmltvfr.fr/xmltv/xmltv.xml",
    )

    def compact(value):
        return re.sub(r"[^a-z0-9]", "", (value or "").casefold())

    def match_rank(node):
        cid = node.get("id") or ""
        base = cid.split("@", 1)[0].split(".", 1)[0]
        names = {compact(n.text) for n in node.findall("display-name")}
        if cid.casefold() == target_id.casefold():
            return 0
        if cid.casefold() == "tvmonaco.mc":
            return 1
        if compact(base) in {"tvmonaco", "monacotv"}:
            return 2
        if names & {"tvmonaco", "monacotv"}:
            return 3
        return None

    def read_only_monaco(stream):
        # XMLTV places channel declarations before programmes. Keep only
        # matching channel definitions and their programmes in memory.
        candidates = {}
        programmes = {}
        doc = None
        depth = 0
        for event, node in ET.iterparse(stream, events=("start", "end")):
            if event == "start":
                if depth == 0:
                    doc = node
                    if doc.tag != "tv":
                        raise ValueError("Invalid XMLTV file")
                depth += 1
                continue
            depth -= 1
            if depth != 1:
                continue
            if node.tag == "channel":
                rank = match_rank(node)
                cid = node.get("id")
                if cid and rank is not None:
                    if cid in candidates:
                        raise ValueError("Duplicate TV Monaco channel declaration")
                    candidates[cid] = (rank, node)
                    programmes[cid] = []
            elif node.tag == "programme":
                cid = node.get("channel")
                if cid in programmes:
                    programmes[cid].append(node)
            doc.remove(node)
        if not candidates:
            raise ValueError("TV Monaco not found in XMLTV guide")

        # Select a single unambiguous source with valid future programming.
        choices = []
        now = datetime.now(timezone.utc)
        for cid, (rank, channel) in candidates.items():
            valid = []
            seen = set()
            has_future = False
            for node in programmes[cid]:
                try:
                    a = datetime.strptime(node.get("start"), "%Y%m%d%H%M%S %z")
                    b = datetime.strptime(node.get("stop"), "%Y%m%d%H%M%S %z")
                except (ValueError, TypeError):
                    continue
                if b <= a or (a, b) in seen or not (node.findtext("title") or "").strip():
                    continue
                seen.add((a, b))
                valid.append(node)
                has_future = has_future or b > now
            if valid and has_future:
                choices.append((rank, cid, channel, valid))
        if not choices:
            raise ValueError("TV Monaco has no valid future programmes")
        choices.sort(key=lambda item: item[0])
        if len(choices) > 1 and choices[0][0] == choices[1][0]:
            raise ValueError("Ambiguous TV Monaco source identifiers")
        return choices[0][1:]

    if any(p.get("channel") == target_id for p in root.findall("programme")):
        print("TV MONACO: existing schedule preserved")
        return 0

    # A failure in this optional third source must not block publication.
    for url in urls:
        try:
            print("TV MONACO - downloading:", url)
            request = urllib.request.Request(url, headers={"User-Agent": "EPG-France/1.0"})
            with urllib.request.urlopen(request, timeout=180) as response:
                with io.BufferedReader(response) as buffer:
                    if buffer.peek(2).startswith(b"\x1f\x8b"):
                        with gzip.GzipFile(fileobj=buffer) as stream:
                            source_id, channel, programmes = read_only_monaco(stream)
                    else:
                        source_id, channel, programmes = read_only_monaco(buffer)
            # Prepare all records before modifying the unified XML.
            channel.set("id", target_id)
            display = channel.find("display-name")
            if display is None:
                display = ET.Element("display-name")
                channel.insert(0, display)
            display.text = "TV Monaco"
            for node in programmes:
                node.set("channel", target_id)
        except Exception as error:
            print(f"TV MONACO SOURCE ERROR: {type(error).__name__}: {error}")
            continue

        # Add exactly one channel definition and its programming only.
        # If a definition already exists without programmes, retain it.
        if target_id not in channel_ids:
            root.insert(len(root.findall("channel")), channel)
            channel_ids.add(target_id)
        root.extend(programmes)
        print(f"TV MONACO ADDED: {source_id} -> {target_id} | {len(programmes)} programmes")
        return len(programmes)

    print("TV MONACO: unavailable; original unified EPG preserved")
    return 0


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

# Optional Pluto TV extension. If any global validation fails, roll back
# all appended records and publish the original unified EPG instead.
original_length = len(merged)
try:
    programme_count += extend_pluto_epg(merged)
except Exception as error:
    del merged[original_length:]
    print(f"PLUTO EXTENSION DISCARDED: {type(error).__name__}: {error}")
    print("Original unified EPG preserved.")

# Optional TV Monaco import, independent of the Pluto extension.
programme_count += add_tv_monaco(merged, channel_ids)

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
