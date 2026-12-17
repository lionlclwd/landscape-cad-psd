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
PLAY_SURFACES = {
    'sandpit': ('游戏沙坑', r'[沙砂](?:坑|池)|(?:戏|玩|挖)[沙砂](?:区|场|地)?|\bsand ?(?:pit|box|play)(?: area)?\b'),
    'wading_pool': ('儿童戏水池', r'(?:嬉|戏|玩|涉)水池|儿童(?:浅水池|浅池)|\b(?:wading|paddling) pool\b'),
    'splash_pad': ('喷泉戏水地坪', r'旱喷(?:泉)?|喷泉戏水区|喷[淋水]戏水区|\b(?:splash pad|spray ground)\b'),
}
NON_PLAY = re.compile(r'跳远|跳高|田径|高尔夫|消防|沉[沙砂]|集[沙砂]|滤[沙砂]|蓄水|排水|沙坑球|池壁|池岸|池沿|压顶|栏杆|'
                      r'收边|边框|围边|挡边|管道|喷头|尺寸|投影|\b(?:long jump|golf|bunker|border|edge|drain)\b', re.I)


def play_surface(name):
    name = name.replace('_', ' ').replace('-', ' ')
    if EXCLUDE.search(name) or NON_PLAY.search(name):
        return None
    matches = [key for key, (_, pattern) in PLAY_SURFACES.items() if re.search(pattern, name, re.I)]
    return matches[0] if len(matches) == 1 else None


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
    if play_surface(name):
        return 'playground'
    if any(re.search(pattern, name, re.I) for _, pattern in PLAY_SURFACES.values()):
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


def color_activity_faces(geom, *, style_id, setting, forbidden_specs, is_court, palette=None):
    choices = _select(style_id, setting, forbidden_specs)
    report = {}
    activity_faces = []
    for group in ("paving", "landscape", "extra"):
        ordinary = []
        for face in geom.get(group, []):
            name = face_evidence(face)
            kind = activity_kind(name)
            if kind not in choices or not face.get("loops") or is_court(face, name):
                ordinary.append(face)
                continue
            preset, colors = choices[kind]
            surface = play_surface(name) if kind == 'playground' else None
            role = surface or _activity_role(name)
            if surface:
                water = (palette or {}).get('water') or '78BDCC'
                colors = dict(colors, sandpit='E8CCA0', wading_pool=water, splash_pad=colors['secondary'])
            record = report.setdefault(kind, {"preset": preset, "colors": dict(colors), "used_roles": Counter()})
            record["used_roles"][role] += 1
            color = face.get('locked_color', colors[role])
            if record['used_roles'][role] == 1 or color == colors[role]:
                record['colors'][role] = color
            item = dict(face, color=color, activity_kind=kind, activity_role=role)
            if kind == 'playground':
                item['play_surface'] = surface or 'elastic'
            activity_faces.append(item)
        if group in geom:
            geom[group] = ordinary
    if activity_faces:
        order = {"primary": 0, "secondary": 1, "accent": 2}
        geom["activities"] = sorted(activity_faces, key=lambda face: order.get(face["activity_role"], 3))
    return report


def face_evidence(face):
    return ' '.join((face['name'], face.get('source_layer', ''), face.get('play_label', ''))).replace('_', ' ')


def activity_legend_color(label, report):
    entry = report.get(activity_kind(label))
    if entry:
        role = play_surface(label) or _activity_role(label)
        return entry["colors"][role] if role in entry["used_roles"] else None
    return None
