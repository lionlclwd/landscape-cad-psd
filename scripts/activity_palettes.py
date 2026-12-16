"""Select and apply color presets to registered sports and playground surfaces."""
import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

from aesthetic_system import matches_forbidden


REFERENCES = Path(__file__).resolve().parents[1] / "references"
SPORTS = re.compile(r"运动(?:活动)?区|运动场|多功能运动|健身(?:活动)?区|体能区|健身广场|轮滑(?:区|场)|滑板(?:区|场)|"
                    r"\b(?:sports? activity|fitness (?:area|zone)|skatepark|multi[- ]sport area)\b", re.I)
PLAY = re.compile(r"儿童(?:活动|游乐|游戏|乐园|区)|亲子(?:活动|游乐|游戏|区)|童趣乐园|"
                  r"\b(?:playground|children.?s play(?: area)?|kids.? play(?: area)?)\b", re.I)
EXCLUDE = re.compile(r"器械|设备|设施|标注|图例|标题|边线|边界线|拆除|索引|座椅|投影|雨棚|亭|屋面|"
                     r"\b(?:equipment|annotation|legend|outline|furniture|shadow)\b", re.I)
SECONDARY = re.compile(r"次区|次色|外圈|外围|环带|缓冲|收边|过渡|\b(?:secondary|apron|border|buffer)\b", re.I)
ACCENT = re.compile(r"重点|点缀|强调|跳色|图案|\b(?:accent|motif|highlight)\b", re.I)
KINDS = ("sports", "playground")


@lru_cache(maxsize=1)
def activity_catalog():
    return json.loads((REFERENCES / "activity-palettes.json").read_text("utf-8"))


@lru_cache(maxsize=1)
def _profile_sources():
    profiles = json.loads((REFERENCES / "style-profiles.json").read_text("utf-8"))["profiles"]
    return {row["id"]: row["source_id"] for row in profiles}


def activity_kind(name):
    name = name.replace("_", " ")
    if EXCLUDE.search(name):
        return None
    play, sports = PLAY.search(name), SPORTS.search(name)
    if bool(play) != bool(sports):
        return "playground" if play else "sports"
    return None


def activity_default(style_id):
    catalog = activity_catalog()
    return catalog["by_source"].get(_profile_sources().get(style_id), catalog["default"])


def _activity_role(name):
    if ACCENT.search(name):
        return "accent"
    if SECONDARY.search(name):
        return "secondary"
    return "primary"


def _select(style_id, setting, forbidden_specs):
    catalog = activity_catalog()
    presets = catalog["presets"]
    overrides = setting if isinstance(setting, dict) else dict.fromkeys(KINDS, setting)
    if unknown := overrides.keys() - set(KINDS):
        raise ValueError(f"Unknown activity palette categories: {', '.join(sorted(unknown))}")
    selected = {}
    preferred = activity_default(style_id)
    for kind in KINDS:
        choice = overrides.get(kind)
        if choice is False or choice == "off":
            continue
        if choice is None or choice is True or choice == "auto":
            candidates = dict.fromkeys((preferred, catalog["default"], *presets))
            choice = next((key for key in candidates if not any(
                matches_forbidden(color, forbidden_specs) for color in presets[key][kind].values())), None)
            if choice is None:
                continue
        elif not isinstance(choice, str) or choice not in presets:
            raise ValueError(f"Unknown {kind} activity palette: {choice!r}")
        selected[kind] = (choice, presets[choice][kind])
    return selected


def color_activity_faces(geom, *, style_id, setting, forbidden_specs, is_court):
    choices = _select(style_id, setting, forbidden_specs)
    report = {}
    activity_faces = []
    for group in ("paving", "landscape", "extra"):
        ordinary = []
        for face in geom.get(group, []):
            name = (face["name"] + " " + face.get("source_layer", "")).replace("_", " ")
            kind = activity_kind(name)
            if kind not in choices or not face.get("loops") or is_court(face, name):
                ordinary.append(face)
                continue
            preset, colors = choices[kind]
            role = _activity_role(name)
            record = report.setdefault(kind, {"preset": preset, "colors": colors, "used_roles": Counter()})
            record["used_roles"][role] += 1
            activity_faces.append(dict(face, color=colors[role], activity_kind=kind, activity_role=role))
        if group in geom:
            geom[group] = ordinary
    if activity_faces:
        order = {"primary": 0, "secondary": 1, "accent": 2}
        geom["activities"] = sorted(activity_faces, key=lambda face: order[face["activity_role"]])
    return report


def activity_legend_color(label, report):
    entry = report.get(activity_kind(label))
    if entry:
        role = _activity_role(label)
        return entry["colors"][role] if role in entry["used_roles"] else None
    return None
