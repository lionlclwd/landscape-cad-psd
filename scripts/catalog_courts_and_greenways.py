"""Curate and index verified reference imagery and fixed palettes for sports courts and colored greenways."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from _io_utils import configure_utf8_stdio

SKILL = Path(__file__).resolve().parents[1]
ROOT = SKILL.parent
STAGING = ROOT / ".cache" / "court_track_staging"
ARCHIVE_DIR = ROOT / "分析成果" / "球场与绿道意向图"
ARCHIVE_CATALOG = ARCHIVE_DIR / "catalog.json"
REF_JSON = SKILL / "references" / "courts-and-greenways.json"
REF_HTML = SKILL / "references" / "courts-and-greenways-guide.html"


# Curated visually verified images from staging (zero stock watermarks, verified colors & markings).
# Tuple: (staging_id, archive_id, domain, category, folder_rel, subcategory, view_type, title, observed_features, crop_box_frac)
CURATED_REFS = [
    # ==================== 01 球场固定配色 ====================
    # 01 篮球场
    (
        "court_basketball_03", "court-bball-01", "sports_courts", "basketball",
        "01-球场固定配色/01-篮球场", "red_green_classic", "bird_eye",
        "经典红绿撞色硅PU室外篮球场",
        "草绿比赛主区配铁红缓冲区、三秒区与中圈，纯白5cm标准标线边界清晰。",
        (0.0, 0.08, 1.0, 0.92),
    ),
    (
        "court_basketball_04", "court-bball-02", "sports_courts", "basketball",
        "01-球场固定配色/01-篮球场", "dual_blue_gold_key", "aerial_top_down",
        "北京密云奥林匹克公园双蓝配黄三秒区篮球场航拍",
        "宝蓝内场配天蓝外围缓冲带，明黄三秒区与中圈锚定视觉焦点，纯白标线清晰，顶部衔接白色收边红色跑道。",
        None,
    ),
    (
        "court_basketball_01", "court-bball-03", "sports_courts", "basketball",
        "01-球场固定配色/01-篮球场", "modern_ice_blue", "eye_level",
        "鄂尔多斯智慧体育公园低饱和双蓝篮球场（PLAT ASIA）",
        "灰蓝外围配雾蓝/浅蓝活动区与圆环图形，色调克制，融入周边林荫绿地。",
        None,
    ),
    (
        "court_basketball_02", "court-bball-04", "sports_courts", "basketball",
        "01-球场固定配色/01-篮球场", "modern_warm_yellow_gray", "bird_eye",
        "宜昌发展大道篮球公园暖黄灰主题球场（HID）",
        "中灰硬质底面配低饱和暖黄与浅灰分区圆场，适合城市更新与现代活力公园主题。",
        None,
    ),
    (
        "court_basketball_07", "court-bball-05", "sports_courts", "basketball",
        "01-球场固定配色/01-篮球场", "blue_green_combo", "eye_level",
        "蓝绿分区室外复合篮球与羽毛球场",
        "宝蓝外围底色承托深翠绿内场，白线清晰区隔多球种区域。",
        None,
    ),

    # 02 网球场
    (
        "court_tennis_01", "court-tennis-01", "sports_courts", "tennis",
        "01-球场固定配色/02-网球场", "us_open_blue_green", "bird_eye",
        "美网经典蓝内场配绿外场标准硬地网球场",
        "最经典硬地网球场配色，宝蓝有效赛区与翡翠绿缓冲区高辨识度分色，纯白单双打线清晰利落。",
        None,
    ),
    (
        "court_tennis_03", "court-tennis-02", "sports_courts", "tennis",
        "01-球场固定配色/02-网球场", "aus_open_dual_blue", "bird_eye",
        "澳网经典深蓝内场配浅蓝外场硬地网球场",
        "深海蓝赛区配明亮天蓝缓冲区，同色系明度拉开，白色球场标线辨识度高。",
        None,
    ),
    (
        "court_tennis_04", "court-tennis-03", "sports_courts", "tennis",
        "01-球场固定配色/02-网球场", "aus_open_dual_blue", "aerial_top_down",
        "垂直俯视双蓝配色硬地网球场",
        "近垂直俯拍视角直观展示双蓝内外场面积比例与纯白单双打标线排版。",
        None,
    ),
    (
        "court_tennis_10", "court-tennis-04", "sports_courts", "tennis",
        "01-球场固定配色/02-网球场", "classic_double_green", "bird_eye",
        "传统双绿硬地网球场（深灰绿内场配浅草绿外场）",
        "沉稳深灰绿比赛区搭配柔和草绿外围，低饱和且与公园绿地自然协调，适合住宅与生态公园彩平。",
        None,
    ),
    (
        "court_tennis_08", "court-tennis-05", "sports_courts", "tennis",
        "01-球场固定配色/02-网球场", "roland_garros_clay", "aerial_top_down",
        "法网红土网球场正俯瞰航拍",
        "经典赤陶砖红土场地嵌入浓绿树阵与灰白硬质广场中，红绿对比鲜明，纯白标线锐利可读。",
        None,
    ),

    # 03 羽毛球场
    (
        "court_badminton_05", "court-badminton-01", "sports_courts", "badminton",
        "01-球场固定配色/03-羽毛球场", "bwf_emerald_green", "bird_eye",
        "羽联经典翠绿配深绿外围羽毛球场",
        "标准翡翠绿赛区配略深墨绿外围与纯白4cm单双打线，视觉识别度最高。",
        None,
    ),
    (
        "court_badminton_03", "court-badminton-02", "sports_courts", "badminton",
        "01-球场固定配色/03-羽毛球场", "green_terracotta_apron", "eye_level",
        "室外翠绿内场配砖红缓冲区羽毛球场",
        "鲜明翠绿塑胶比赛区搭配砖红收边缓冲带与白色双打标线，常见于社区公园室外球场。",
        None,
    ),
    (
        "court_badminton_01", "court-badminton-03", "sports_courts", "badminton",
        "01-球场固定配色/03-羽毛球场", "modern_sky_blue_park", "aerial_top_down",
        "鄂尔多斯智慧体育公园林荫蓝调羽毛球场（PLAT ASIA）",
        "现代运动公园低饱和冰蓝内场配雾霾蓝外围，白色标线与树阵阴影层次清楚。",
        None,
    ),
    (
        "court_badminton_02", "court-badminton-04", "sports_courts", "badminton",
        "01-球场固定配色/03-羽毛球场", "cobalt_blue_forest_green", "bird_eye",
        "小区室外EPDM宝蓝配深绿羽毛球场",
        "宝蓝赛区配深绿围边与白色标线，适合住宅区与综合运动场。",
        None,
    ),

    # 04 排球场
    (
        "court_volleyball_06", "court-volleyball-01", "sports_courts", "volleyball",
        "01-球场固定配色/04-排球场", "fivb_orange_blue", "bird_eye",
        "国际经典橙色内场配海蓝外围室外排球场",
        "FIVB 标准暖橙/珊瑚橙比赛区搭配明亮天蓝/海蓝无障缓冲区，纯白5cm边线及3米进攻线分明。",
        None,
    ),
    (
        "court_volleyball_01", "court-volleyball-02", "sports_courts", "volleyball",
        "01-球场固定配色/04-排球场", "dual_blue_slate", "aerial_top_down",
        "正俯瞰深蓝外框配冰蓝与宝蓝分区排球场",
        "高空正拍清晰呈现三层蓝灰冷色阶（深海蓝外围、浅灰蓝赛区与宝蓝核心区）及白色标线。",
        None,
    ),
    (
        "court_volleyball_05", "court-volleyball-03", "sports_courts", "volleyball",
        "01-球场固定配色/04-排球场", "terracotta_sage_pu", "eye_level",
        "室外硅PU砖红配灰绿排球场",
        "沉稳砖红内场配低饱和灰绿外场及纯白标线，贴合公园与学校运动场日常配色。",
        None,
    ),
    (
        "court_volleyball_07", "court-volleyball-04", "sports_courts", "volleyball",
        "01-球场固定配色/04-排球场", "modern_dual_blue", "eye_level",
        "现代双蓝拼装室外排球场",
        "浅蓝与灰蓝组合搭配纯白标线，整体清透低噪。",
        None,
    ),

    # 05 匹克球场
    (
        "court_pickleball_02", "court-pickleball-01", "sports_courts", "pickleball",
        "01-球场固定配色/05-匹克球场", "three_zone_blue_green", "aerial_top_down",
        "四联标准匹克球场三区撞色航拍",
        "典型匹克球三区配色，深宝蓝发球区配浅冰蓝非截击区（厨房区NVZ）与草绿缓冲区，纯白标线清晰。",
        None,
    ),
    (
        "court_pickleball_03", "court-pickleball-02", "sports_courts", "pickleball",
        "01-球场固定配色/05-匹克球场", "blue_inner_slate_green", "bird_eye",
        "室外宝蓝内场配灰绿外围匹克球场",
        "明快宝蓝比赛区配低饱和灰绿外围铺面与纯白标线，边缘干净利落。",
        None,
    ),

    # 06 足球场与五人制
    (
        "court_football_03", "court-football-01", "sports_courts", "football_futsal",
        "01-球场固定配色/06-足球场与五人制", "striped_turf_red_apron", "aerial_top_down",
        "双色条纹人造草坪足球场配红色外围跑道航拍",
        "正俯瞰呈现经典深浅双绿交替剪草条纹、纯白禁区与中圈标线及外侧铁红缓冲跑道。",
        None,
    ),
    (
        "court_football_04", "court-football-02", "sports_courts", "football_futsal",
        "01-球场固定配色/06-足球场与五人制", "futsal_striped_green_blue", "bird_eye",
        "五人制双色草坪足球场配蓝绿外框",
        "明快双色绿条纹人造草皮配清晰白线，外侧衔接蓝绿色塑胶缓冲带。",
        None,
    ),
    (
        "court_football_01", "court-football-03", "sports_courts", "football_futsal",
        "01-球场固定配色/06-足球场与五人制", "park_natural_turf", "eye_level",
        "鄂尔多斯智慧体育公园林荫人造草足球场（PLAT ASIA）",
        "偏自然暖橄榄绿调的人造草坪配纯白标线，与公园乔木林带柔和融合。",
        None,
    ),

    # 07 乒乓球场
    (
        "court_tabletennis_03", "court-tabletennis-01", "sports_courts", "table_tennis",
        "01-球场固定配色/07-乒乓球场", "red_pu_blue_tables", "eye_level",
        "室外铁红硅PU地坪配经典蓝色乒乓球台阵列",
        "铁红塑胶地坪与深蓝球台形成经典冷暖对比，俯视中以深蓝矩形台面加纯白边线和中线表达球台。",
        None,
    ),
    (
        "court_tabletennis_04", "court-tabletennis-02", "sports_courts", "table_tennis",
        "01-球场固定配色/07-乒乓球场", "gray_paving_blue_tables", "eye_level",
        "社区林荫石材地坪配蓝色室外乒乓球台",
        "中性灰石/透水铺装承托深蓝球台及纯白台面标线，适合住宅与口袋公园乒乓球区。",
        None,
    ),

    # 08 门球场
    (
        "court_gateball_04", "court-gateball-01", "sports_courts", "gateball",
        "01-球场固定配色/08-门球场", "turf_green_red_border", "bird_eye",
        "标准人造草坪门球场（草绿内场配砖红通道）",
        "规范门球场色带由翡翠绿人造草比赛区、纯白边线、外圈砖红缓冲通道与深绿外框组成。",
        None,
    ),
    (
        "court_gateball_02", "court-gateball-02", "sports_courts", "gateball",
        "01-球场固定配色/08-门球场", "turf_green_red_border", "eye_level",
        "门球场白线与砖红限制区细节",
        "近距展示人造草坪绿面、白色界线及转角砖红发球缓冲带的清晰界定。",
        None,
    ),
    (
        "court_gateball_01", "court-gateball-03", "sports_courts", "gateball",
        "01-球场固定配色/08-门球场", "park_aerial_gateball", "aerial_top_down",
        "公园林荫门球场正俯瞰航拍",
        "高空垂直俯视可见翠绿草坪矩形场地、外圈砖红细边、纯白界线与周边乔木阴影关系。",
        None,
    ),

    # 09 综合球场与彩平总图
    (
        "court_multi_01", "court-multi-01", "sports_courts", "multi_court",
        "01-球场固定配色/09-综合球场与彩平总图", "park_court_cluster", "aerial_top_down",
        "鄂尔多斯智慧体育公园综合球场群航拍1（PLAT ASIA）",
        "足球草绿、蓝调篮羽球场与浅灰步道在林地间形成清晰功能色块层级。",
        None,
    ),
    (
        "court_multi_02", "court-multi-02", "sports_courts", "multi_court",
        "01-球场固定配色/09-综合球场与彩平总图", "park_court_cluster", "aerial_top_down",
        "鄂尔多斯智慧体育公园综合球场群航拍2（PLAT ASIA）",
        "圆形足球草坪与相邻蓝色硬地球场通过白色标线与弧形树带统筹，层次丰富。",
        None,
    ),
    (
        "court_basketball_05", "court-multi-03", "sports_courts", "multi_court",
        "01-球场固定配色/09-综合球场与彩平总图", "stadium_park_cluster", "aerial_top_down",
        "深圳体育中心四大球场群与红跑道鸟瞰（LOLA）",
        "足球绿场、蓝绿网球场群、篮球场与红色跑道在同一场地内分色清晰，高识别度。",
        (0.0, 0.30, 1.0, 0.96),
    ),
    (
        "plan_sports_01", "court-plan-01", "sports_courts", "multi_court",
        "01-球场固定配色/09-综合球场与彩平总图", "masterplan_drawing", "masterplan_drawing",
        "汤泉湖体育运动公园彩色总平面图（织地社）",
        "实际彩平总图以沉稳绿地与水面为底，用白色收边细线勾勒慢跑环线与运动场边界。",
        None,
    ),

    # ==================== 02 绿道与慢跑道（明确白色收边） ====================
    # 01 蓝色跑道
    (
        "track_blue_02", "track-blue-01", "greenways_and_jogging_tracks", "blue_track",
        "02-绿道与慢跑道-白色收边/01-蓝色跑道", "sky_blue_waterfront", "bird_eye",
        "普宁星河明珠湾滨水蓝色慢跑道白色收边（希尔景观）",
        "高辨识度湖蓝塑胶跑道两侧拉出连续纯白实线收边，外侧紧邻深灰车行道与翠绿绿化隔离带。",
        None,
    ),
    (
        "track_red_02", "track-blue-02", "greenways_and_jogging_tracks", "blue_track",
        "02-绿道与慢跑道-白色收边/01-蓝色跑道", "slate_blue_woodland", "aerial_top_down",
        "鄂尔多斯智慧体育公园林荫蓝色跑道俯瞰（PLAT ASIA）",
        "沉稳海蓝/雾霾蓝跑道穿行密林，两侧浅白石材与白色边线界定清晰，与林荫深绿协调。",
        None,
    ),
    (
        "track_gray_05", "track-blue-03", "greenways_and_jogging_tracks", "blue_track",
        "02-绿道与慢跑道-白色收边/01-蓝色跑道", "residential_lake_blue", "aerial_top_down",
        "长沙中海阅溪府住区蓝色慢跑道白色收边航拍（派澜设计）",
        "典型住宅大区俯瞰，浅湖蓝双道慢跑道具备明确双侧纯白实线收边、白色中线及白色里程标识。",
        None,
    ),
    (
        "track_blue_06", "track-blue-04", "greenways_and_jogging_tracks", "blue_track",
        "02-绿道与慢跑道-白色收边/01-蓝色跑道", "park_blue_dashed_center", "eye_level",
        "公园蓝色慢跑道双白收边与白色中虚线",
        "蓝跑道与浅灰人行道并置，蓝色带两侧明确纯白实线收边，中间设白色虚线分道。",
        None,
    ),
    (
        "track_red_04", "track-blue-05", "greenways_and_jogging_tracks", "blue_track",
        "02-绿道与慢跑道-白色收边/01-蓝色跑道", "deep_blue_permeable", "eye_level",
        "滨湖深蓝透水沥青绿道双白实线收边",
        "低饱和深海蓝透水铺面颗粒细腻，两侧锐利纯白实线收边配白色落叶地标，旁接暖砂色步行道。",
        None,
    ),

    # 02 紫色跑道
    (
        "track_purple_08", "track-purple-01", "greenways_and_jogging_tracks", "purple_track",
        "02-绿道与慢跑道-白色收边/02-紫色跑道", "paris_lavender_violet", "bird_eye",
        "巴黎2024法兰西体育场双调薰衣草紫跑道白线",
        "标志性巴黎奥运双紫配色（薰衣草浅紫主道配深丁香紫辅助区），纯白收边与分道线对比极致清爽。",
        None,
    ),
    (
        "track_purple_03", "track-purple-02", "greenways_and_jogging_tracks", "purple_track",
        "02-绿道与慢跑道-白色收边/02-紫色跑道", "hangzhou_lavender_track", "bird_eye",
        "杭州巴黎紫主题跑道白色边线与分道线",
        "柔和薰衣草紫塑胶跑道配清晰纯白双侧收边及分道线，与周边草绿场地形成时尚紫绿互补。",
        None,
    ),
    (
        "track_purple_14", "track-purple-03", "greenways_and_jogging_tracks", "purple_track",
        "02-绿道与慢跑道-白色收边/02-紫色跑道", "hangzhou_lavender_track", "aerial_top_down",
        "杭州薰衣草紫跑道高空垂直俯视",
        "近垂直视角直接呈现紫色底面明度与纯白平行收边线的线宽比例。",
        None,
    ),
    (
        "track_purple_12", "track-purple-04", "greenways_and_jogging_tracks", "purple_track",
        "02-绿道与慢跑道-白色收边/02-紫色跑道", "plum_purple_greenway", "eye_level",
        "绍兴竹林梅紫色生态绿道双白实线收边",
        "深梅紫/暗紫色彩色沥青绿道穿行翠竹林，两侧拉出宽幅纯白实线收边，沉稳耐看。",
        None,
    ),
    (
        "track_purple_05", "track-purple-05", "greenways_and_jogging_tracks", "purple_track",
        "02-绿道与慢跑道-白色收边/02-紫色跑道", "morandi_slate_purple", "eye_level",
        "广州紫泥堂灰紫环岛绿道白色标线",
        "莫兰迪低饱和灰紫沥青环岛绿道配白色收边、虚线及骑行标线，高雅柔和。",
        None,
    ),

    # 03 红色跑道
    (
        "track_red_01", "track-red-01", "greenways_and_jogging_tracks", "red_track",
        "02-绿道与慢跑道-白色收边/03-红色跑道", "terracotta_park_loop", "aerial_top_down",
        "鄂尔多斯智慧体育公园砖红主跑道环航拍（PLAT ASIA）",
        "砖红/铁红主环跑道与浅灰慢行道并排蜿蜒，外缘以清晰白线与浅色平石收边，串联全场球场与草坪。",
        None,
    ),
    (
        "track_red_03", "track-red-02", "greenways_and_jogging_tracks", "red_track",
        "02-绿道与慢跑道-白色收边/03-红色跑道", "coral_red_park_loop", "aerial_top_down",
        "汤泉湖体育运动公园珊瑚红跑道环航拍（织地社）",
        "鲜明暖红跑道环在大草坪中画出高辨识流线，两侧浅白石材路缘石明确收边。",
        None,
    ),
    (
        "track_gray_09", "track-red-03", "greenways_and_jogging_tracks", "red_track",
        "02-绿道与慢跑道-白色收边/03-红色跑道", "iron_red_double_white", "eye_level",
        "公园铁红透水绿道明确双侧纯白实线收边",
        "经典铁红透水路面配两侧连续纯白实线收边、外侧浅灰花岗岩平石与白色跑道地标。",
        None,
    ),
    (
        "track_blue_07", "track-red-04", "greenways_and_jogging_tracks", "red_track",
        "02-绿道与慢跑道-白色收边/03-红色跑道", "brick_red_canopy_greenway", "eye_level",
        "林荫砖红绿道双侧纯白实线收边",
        "砖红沥青绿道在林荫下依靠两侧加粗纯白实线收边清晰凸显边缘边界。",
        None,
    ),
    (
        "track_gray_06", "track-red-05", "greenways_and_jogging_tracks", "red_track",
        "02-绿道与慢跑道-白色收边/03-红色跑道", "classic_epdm_red_woodland", "eye_level",
        "疏林草地经典铁红塑胶慢跑道双白收边",
        "铁红塑胶跑道两侧明确纯白实线收边，在树影斑驳的草坡中保持连续可读。",
        None,
    ),
    (
        "track_red_07", "track-red-06", "greenways_and_jogging_tracks", "red_track",
        "02-绿道与慢跑道-白色收边/03-红色跑道", "urban_terracotta_ribbon", "eye_level",
        "深圳体育中心城市广场铁红跑道白色收边（LOLA）",
        "现代灰白广场中的砖红慢跑道，靠两侧纯白收边线与浅灰广场干净分界。",
        None,
    ),

    # 04 灰色跑道
    (
        "track_gray_08", "track-gray-01", "greenways_and_jogging_tracks", "gray_track",
        "02-绿道与慢跑道-白色收边/04-灰色跑道", "charcoal_asphalt_lakeside", "eye_level",
        "青岛滨水深炭灰沥青绿道双白收边与白虚中线",
        "深炭灰细粒沥青绿道搭配极清晰的纯白双侧实线收边和白色中心虚线，现代极简公园标杆。",
        None,
    ),
    (
        "track_purple_06", "track-gray-02", "greenways_and_jogging_tracks", "gray_track",
        "02-绿道与慢跑道-白色收边/04-灰色跑道", "mid_gray_smart_jogging", "eye_level",
        "深圳莲花山公园中灰智慧慢跑道双白收边与里程标",
        "中灰沥青跑道依靠两侧连续纯白实线收边、白色奔跑图标与里程数，明确区别于普通园路。",
        None,
    ),
    (
        "track_gray_02", "track-gray-03", "greenways_and_jogging_tracks", "gray_track",
        "02-绿道与慢跑道-白色收边/04-灰色跑道", "charcoal_park_greenway", "eye_level",
        "北京朝阳深灰沥青慢行绿道双白实线收边",
        "深灰沥青底配双侧明确纯白实线收边及步行地标，两侧绿篱饱满夹道。",
        None,
    ),
    (
        "track_gray_07", "track-gray-04", "greenways_and_jogging_tracks", "gray_track",
        "02-绿道与慢跑道-白色收边/04-灰色跑道", "mid_gray_woodland_cycling", "eye_level",
        "林荫中灰沥青骑行慢跑绿道双白收边与白虚线",
        "中灰沥青林荫绿道采用双侧连续纯白实线收边与白色虚线中线，适合生态与滨水彩平。",
        (0.18, 0.0, 0.82, 1.0),
    ),
    (
        "track_gray_10", "track-gray-05", "greenways_and_jogging_tracks", "gray_track",
        "02-绿道与慢跑道-白色收边/04-灰色跑道", "warm_light_gray_greenway", "eye_level",
        "林间浅暖灰沥青绿道清晰双白实线收边",
        "浅暖灰细粒沥青在林间草地中用加粗双侧纯白实线收边与白色中线强化路线感。",
        None,
    ),

    # 05 双色分流绿道
    (
        "track_gray_01", "track-dual-01", "greenways_and_jogging_tracks", "dual_lane_track",
        "02-绿道与慢跑道-白色收边/05-双色分流绿道", "blue_gray_coastal_dual", "eye_level",
        "青岛滨海灰蓝双色分流绿道白色收边",
        "灰沥青步行道与湖蓝骑行道并置，外缘与分道均用纯白实线、虚线及白色人车图标界定。",
        None,
    ),
    (
        "track_purple_11", "track-dual-02", "greenways_and_jogging_tracks", "dual_lane_track",
        "02-绿道与慢跑道-白色收边/05-双色分流绿道", "red_blue_park_dual", "eye_level",
        "公园红蓝双色慢跑骑行绿道纯白收边",
        "砖红跑步道与海蓝骑行道并行，双侧与中缝全线使用纯白实线清晰收边。",
        None,
    ),
]


SPORTS_COURT_SPECS = {
    "basketball": {
        "name_cn": "篮球场",
        "aliases": ["篮球", "篮球场", "全场篮球", "半场篮球", "三人篮球", "basketball", "basketball_full", "basketball_half"],
        "standard_dimensions_m": {"full": [28.0, 15.0], "half_3x3": [15.0, 11.0], "runoff_min_m": 2.0},
        "marking_spec": {"line_color": "FFFFFF", "physical_width_cm": 5.0, "plan_graphic_width_m": 0.14},
        "default_preset": "red_green_classic",
        "presets": {
            "red_green_classic": {
                "name_cn": "经典红绿撞色（硅PU/丙烯酸）",
                "real_world_hex": {"inner_court": "3B8A63", "outer_apron": "A6463D", "accent_zone": "A6463D", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "5A8C6E", "outer_apron": "A86359", "accent_zone": "A86359", "line_color": "FFFFFF"},
                "zoning_note": "三分线内外主赛区为草绿/翠绿，场外缓冲区、三秒区与中圈为铁红/砖红，全套纯白标线。",
                "recommended_styles": ["lush_realistic_park", "residential_gray_green", "traditional_garden"],
            },
            "dual_blue_gold_key": {
                "name_cn": "现代双蓝配暖黄三秒区",
                "real_world_hex": {"inner_court": "246EB9", "outer_apron": "4DA1E0", "accent_zone": "E8B84B", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "4A7BA3", "outer_apron": "789EC0", "accent_zone": "D6B46A", "line_color": "FFFFFF"},
                "zoning_note": "主赛区深宝蓝、缓冲区天蓝，三秒区及中圈用明黄或暖橙提亮，适合活力运动公园与滨水公园。",
                "recommended_styles": ["urban_hardscape", "waterfront_ecological", "flat_fresh_vector"],
            },
            "slate_blue_terracotta": {
                "name_cn": "低饱和灰蓝配砖红（现代住区/公园）",
                "real_world_hex": {"inner_court": "4F6F8C", "outer_apron": "8DA3B5", "accent_zone": "B85B48", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "647F96", "outer_apron": "99AAB8", "accent_zone": "B47363", "line_color": "FFFFFF"},
                "zoning_note": "克制冷蓝灰底搭配砖红三秒区或外围，与浅底叙事和灰绿住区彩平极度协调。",
                "recommended_styles": ["pale_editorial", "residential_gray_green", "editorial_collage"],
            },
        },
    },
    "tennis": {
        "name_cn": "网球场",
        "aliases": ["网球", "网球场", "硬地网球", "红土网球", "tennis", "tennis_doubles", "tennis_singles"],
        "standard_dimensions_m": {"doubles": [23.77, 10.97], "singles": [23.77, 8.23], "enclosure_typical": [36.6, 18.3]},
        "marking_spec": {"line_color": "FFFFFF", "physical_width_cm": 5.0, "plan_graphic_width_m": 0.14},
        "default_preset": "us_open_blue_green",
        "presets": {
            "us_open_blue_green": {
                "name_cn": "美网经典蓝绿硬地（蓝内场+绿外场）",
                "real_world_hex": {"inner_court": "326BA8", "outer_apron": "39865E", "accent_zone": "326BA8", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "517CA3", "outer_apron": "58896D", "accent_zone": "517CA3", "line_color": "FFFFFF"},
                "zoning_note": "景观彩平辨识度最高的网球场固定配色，宝蓝有效赛区搭配森林绿外围缓冲区与纯白单双打线。",
                "recommended_styles": ["lush_realistic_park", "residential_gray_green", "urban_hardscape", "waterfront_ecological"],
            },
            "aus_open_dual_blue": {
                "name_cn": "澳网经典双蓝硬地（深蓝内场+浅蓝外场）",
                "real_world_hex": {"inner_court": "295E9E", "outer_apron": "4DA4DF", "accent_zone": "295E9E", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "4C749E", "outer_apron": "7CA8C9", "accent_zone": "4C749E", "line_color": "FFFFFF"},
                "zoning_note": "深蓝有效区配亮天蓝缓冲外场，清新现代，常见于大型体育公园与滨水场地。",
                "recommended_styles": ["waterfront_ecological", "flat_fresh_vector", "urban_hardscape"],
            },
            "classic_double_green": {
                "name_cn": "传统双绿硬地（深灰绿内场+草绿外场）",
                "real_world_hex": {"inner_court": "416B55", "outer_apron": "65986D", "accent_zone": "416B55", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "587A66", "outer_apron": "7B9C7C", "accent_zone": "587A66", "line_color": "FFFFFF"},
                "zoning_note": "双层绿调自然融入公园林地与高端住区，色彩克制柔和。",
                "recommended_styles": ["pale_editorial", "residential_gray_green", "watercolor_handdrawn", "traditional_garden"],
            },
            "roland_garros_clay": {
                "name_cn": "法网红土球场（赤陶砖红）",
                "real_world_hex": {"inner_court": "C25D3B", "outer_apron": "CF7554", "accent_zone": "C25D3B", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "B86E54", "outer_apron": "C78A72", "accent_zone": "B86E54", "line_color": "FFFFFF"},
                "zoning_note": "暖赤陶红土内场配略浅红土缓冲区，在浓绿树阵中形成经典度假公园焦点。",
                "recommended_styles": ["lush_realistic_park", "terrain_narrative", "watercolor_handdrawn", "editorial_collage"],
            },
        },
    },
    "badminton": {
        "name_cn": "羽毛球场",
        "aliases": ["羽毛球", "羽毛球场", "badminton", "badminton_doubles", "badminton_singles"],
        "standard_dimensions_m": {"doubles": [13.40, 6.10], "singles": [13.40, 5.18], "runoff_min_m": 1.5},
        "marking_spec": {"line_color": "FFFFFF", "physical_width_cm": 4.0, "plan_graphic_width_m": 0.14},
        "default_preset": "bwf_emerald_green",
        "presets": {
            "bwf_emerald_green": {
                "name_cn": "经典羽联双绿（翡翠绿内场+深绿外围）",
                "real_world_hex": {"inner_court": "209673", "outer_apron": "1E6F57", "accent_zone": "209673", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "548A78", "outer_apron": "467162", "accent_zone": "548A78", "line_color": "FFFFFF"},
                "zoning_note": "翡翠蓝绿比赛面配深绿外围与纯白单双打线，与现有新城样图 548A78 完全衔接。",
                "recommended_styles": ["lush_realistic_park", "residential_gray_green", "pale_editorial"],
            },
            "green_terracotta_apron": {
                "name_cn": "社区绿场配砖红围边",
                "real_world_hex": {"inner_court": "249B74", "outer_apron": "B24A45", "accent_zone": "249B74", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "528B77", "outer_apron": "A9655E", "accent_zone": "528B77", "line_color": "FFFFFF"},
                "zoning_note": "翡翠绿赛区外包砖红缓冲走道，在绿地中更容易与周边草坪区分边界。",
                "recommended_styles": ["lush_realistic_park", "flat_fresh_vector", "urban_hardscape"],
            },
            "modern_ice_blue": {
                "name_cn": "现代公园冰蓝/湖蓝双色",
                "real_world_hex": {"inner_court": "3B7CC4", "outer_apron": "7DB2DE", "accent_zone": "3B7CC4", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "5A86AD", "outer_apron": "8EB0CC", "accent_zone": "5A86AD", "line_color": "FFFFFF"},
                "zoning_note": "蓝调塑胶羽毛球场与绿地色相差大，林荫树群下依然清晰易读。",
                "recommended_styles": ["waterfront_ecological", "urban_hardscape", "editorial_collage"],
            },
        },
    },
    "volleyball": {
        "name_cn": "排球场",
        "aliases": ["排球", "排球场", "volleyball"],
        "standard_dimensions_m": {"court": [18.0, 9.0], "attack_zone_m": 3.0, "runoff_min_m": 3.0},
        "marking_spec": {"line_color": "FFFFFF", "physical_width_cm": 5.0, "plan_graphic_width_m": 0.14},
        "default_preset": "fivb_orange_blue",
        "presets": {
            "fivb_orange_blue": {
                "name_cn": "FIVB国际经典蓝橙配色（橙内场+海蓝外围）",
                "real_world_hex": {"inner_court": "E0682A", "outer_apron": "2086D6", "accent_zone": "E88342", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "CC7E56", "outer_apron": "548BB8", "accent_zone": "D6946E", "line_color": "FFFFFF"},
                "zoning_note": "排球场标志性高辨识固定配色，暖橙内场配海蓝无障区，3米进攻区可用微深或微浅橙区分。",
                "recommended_styles": ["lush_realistic_park", "urban_hardscape", "flat_fresh_vector"],
            },
            "dual_blue_slate": {
                "name_cn": "现代三阶蓝灰配色",
                "real_world_hex": {"inner_court": "5B8CC4", "outer_apron": "2C4870", "accent_zone": "8EA6B8", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "6E91B5", "outer_apron": "4A607D", "accent_zone": "9BAEB8", "line_color": "FFFFFF"},
                "zoning_note": "深海蓝外围、灰蓝后场与中蓝进攻区，呈现低饱和现代运动风。",
                "recommended_styles": ["pale_editorial", "waterfront_ecological", "residential_gray_green"],
            },
            "terracotta_sage_pu": {
                "name_cn": "硅PU砖红内场配灰绿外围",
                "real_world_hex": {"inner_court": "B36A5E", "outer_apron": "6E8A7C", "accent_zone": "B36A5E", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "AD766B", "outer_apron": "789184", "accent_zone": "AD766B", "line_color": "FFFFFF"},
                "zoning_note": "沉稳低饱和砖红配灰绿，适合校园与社区公园。",
                "recommended_styles": ["residential_gray_green", "watercolor_handdrawn"],
            },
        },
    },
    "pickleball": {
        "name_cn": "匹克球场",
        "aliases": ["匹克球", "匹克球场", "pickleball"],
        "standard_dimensions_m": {"court": [13.4112, 6.096], "nvz_kitchen_m": 2.1336, "runoff_min_m": 2.4},
        "marking_spec": {"line_color": "FFFFFF", "physical_width_cm": 5.0, "plan_graphic_width_m": 0.14},
        "default_preset": "three_zone_blue_green",
        "presets": {
            "three_zone_blue_green": {
                "name_cn": "经典三区撞色（深蓝发球区+浅蓝厨房区+草绿外围）",
                "real_world_hex": {"inner_court": "2460A7", "outer_apron": "3F8852", "accent_zone": "64BCE8", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "4C76A3", "outer_apron": "5F8E6A", "accent_zone": "84B6CF", "line_color": "FFFFFF"},
                "zoning_note": "匹克球最核心的视觉特征是网前两侧 2.13m 非截击区（厨房区 Kitchen）单独分色，一眼区别于羽毛球场。",
                "recommended_styles": ["lush_realistic_park", "urban_hardscape", "flat_fresh_vector"],
            },
            "blue_terracotta_kitchen": {
                "name_cn": "潮流灰蓝配赤陶厨房区",
                "real_world_hex": {"inner_court": "4A759E", "outer_apron": "688573", "accent_zone": "C86A50", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "5E81A1", "outer_apron": "789180", "accent_zone": "BA7965", "line_color": "FFFFFF"},
                "zoning_note": "蓝灰主区配暖赤陶厨房区，适合精品社区与潮流城市更新公园。",
                "recommended_styles": ["pale_editorial", "residential_gray_green", "editorial_collage"],
            },
        },
    },
    "football_futsal": {
        "name_cn": "足球场 / 五人制足球场",
        "aliases": ["足球", "足球场", "五人制足球", "五人制足球场", "七人制足球场", "futsal", "football", "soccer"],
        "standard_dimensions_m": {"futsal": [40.0, 20.0], "seven_a_side": [60.0, 40.0], "eleven_a_side": [105.0, 68.0]},
        "marking_spec": {"line_color": "FFFFFF", "physical_width_cm": 10.0, "plan_graphic_width_m": 0.18},
        "default_preset": "striped_turf_red_apron",
        "presets": {
            "striped_turf_red_apron": {
                "name_cn": "经典双色条纹人造草坪+铁红外围",
                "real_world_hex": {"inner_court": "397D2E", "outer_apron": "B55449", "accent_zone": "589C42", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "5B8449", "outer_apron": "AD6C62", "accent_zone": "759B5D", "line_color": "FFFFFF"},
                "zoning_note": "深绿与浅绿按 4 至 6m 等宽横向交替形成剪草条纹，配合纯白标线和砖红外围缓冲跑道。",
                "recommended_styles": ["lush_realistic_park", "urban_hardscape", "flat_fresh_vector"],
            },
            "striped_turf_slate_apron": {
                "name_cn": "公园双绿条纹草坪+灰蓝外围",
                "real_world_hex": {"inner_court": "457C3A", "outer_apron": "5C8496", "accent_zone": "679B52", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "618552", "outer_apron": "738E9B", "accent_zone": "7C9E69", "line_color": "FFFFFF"},
                "zoning_note": "柔和草绿条纹配灰蓝或浅灰外框，适合滨水与生态主题公园。",
                "recommended_styles": ["waterfront_ecological", "residential_gray_green", "pale_editorial"],
            },
        },
    },
    "table_tennis": {
        "name_cn": "乒乓球场",
        "aliases": ["乒乓球", "乒乓球场", "乒乓球区", "table_tennis", "ping_pong"],
        "standard_dimensions_m": {"table": [2.74, 1.525], "single_unit_space": [9.0, 5.0]},
        "marking_spec": {"line_color": "FFFFFF", "physical_width_cm": 2.0, "plan_graphic_width_m": 0.08},
        "default_preset": "red_pu_blue_tables",
        "presets": {
            "red_pu_blue_tables": {
                "name_cn": "铁红塑胶地坪+经典深蓝球台",
                "real_world_hex": {"inner_court": "A84B45", "outer_apron": "B8B9B4", "accent_zone": "2A5D9E", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "A86B63", "outer_apron": "C0C1BC", "accent_zone": "4872A1", "line_color": "FFFFFF"},
                "zoning_note": "地坪采用铁红或砖红塑胶，俯视球台以标准深蓝矩形台面加纯白边线和中线绘制，并叠加轻微实体投影。",
                "recommended_styles": ["lush_realistic_park", "urban_hardscape", "flat_fresh_vector"],
            },
            "gray_stone_blue_tables": {
                "name_cn": "灰石/透水地坪+深蓝/墨绿球台",
                "real_world_hex": {"inner_court": "A5A8A3", "outer_apron": "C2C4BE", "accent_zone": "2E618F", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "AEB0AB", "outer_apron": "C6C7C2", "accent_zone": "4C7496", "line_color": "FFFFFF"},
                "zoning_note": "素雅灰调地坪衬托深蓝或墨绿乒乓球台，适合老龄友好与克制住区彩平。",
                "recommended_styles": ["pale_editorial", "residential_gray_green", "traditional_garden"],
            },
        },
    },
    "gateball": {
        "name_cn": "门球场",
        "aliases": ["门球", "门球场", "gateball"],
        "standard_dimensions_m": {"inner_field": [20.0, 15.0], "outer_free_zone_m": 1.0, "total_typical": [22.0, 17.0]},
        "marking_spec": {"line_color": "FFFFFF", "physical_width_cm": 5.0, "plan_graphic_width_m": 0.14},
        "default_preset": "turf_green_red_border",
        "presets": {
            "turf_green_red_border": {
                "name_cn": "标准草绿草坪+砖红外圈缓冲带",
                "real_world_hex": {"inner_court": "378F4A", "outer_apron": "BF4A39", "accent_zone": "2A6D3C", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "5C8E62", "outer_apron": "B0685A", "accent_zone": "4A7250", "line_color": "FFFFFF"},
                "zoning_note": "规范门球场固定涂装为均匀翠绿人造草赛区、清晰纯白限制线及 1m 宽砖红外围缓冲带。",
                "recommended_styles": ["lush_realistic_park", "residential_gray_green", "traditional_garden"],
            },
            "turf_green_stone_border": {
                "name_cn": "草绿草坪+浅灰硬质外框（克制住区版）",
                "real_world_hex": {"inner_court": "458A52", "outer_apron": "B5B7B0", "accent_zone": "356B41", "line_color": "FFFFFF"},
                "plan_harmonized_hex": {"inner_court": "648C69", "outer_apron": "BCBEB7", "accent_zone": "517457", "line_color": "FFFFFF"},
                "zoning_note": "保留草绿人造草场与纯白边线，外围缓冲采用浅灰透水石材，适合浅底低饱和方案。",
                "recommended_styles": ["pale_editorial", "watercolor_handdrawn", "waterfront_ecological"],
            },
        },
    },
}


WHITE_EDGING_BASE = {
    "required": True,
    "side_edge_color": "FFFFFF",
    "side_edge_style": "continuous_double_solid",
    "side_edge_physical_width_m": 0.12,
    "side_edge_plan_width_by_scale_m": {
        "100-200": 0.14,
        "300-600": 0.18,
        "600-1000": 0.24,
        "1000-2000": 0.34,
    },
    "side_edge_inset_m": 0.10,
    "outer_curb_optional_hex": "D2D4CE",
    "center_divider": {
        "enabled_when_width_m_gte": 2.4,
        "color": "FFFFFF",
        "style": "dashed",
        "width_m": 0.10,
        "dash_m": 2.0,
        "gap_m": 2.0,
        "opacity": 0.90,
    },
    "pictograms": {
        "color": "FFFFFF",
        "opacity": 0.90,
        "items": ["距离里程标(100M/500M)", "慢跑/骑行地标图标", "方向箭头"],
    },
    "rendering_note": "所有绿道与慢跑道均须在彩色面层两侧拉出连续、清晰的纯白(#FFFFFF)实线收边，彩色铺面贴图保持低反差细颗粒（如 MAT-0347 或 MAT-0351）以保证白线锐利可读。",
}


GREENWAY_TRACK_SPECS = {
    "blue_track": {
        "name_cn": "蓝色跑道（明确白色收边）",
        "aliases": ["蓝色跑道", "蓝跑道", "蓝色绿道", "蓝色慢跑道", "blue", "blue_track"],
        "default_variant": "lake_blue_standard",
        "white_edging": dict(WHITE_EDGING_BASE),
        "variants": {
            "lake_blue_standard": {
                "name_cn": "活力湖蓝跑道（公园/滨水高频）",
                "real_world_hex": "2E88C7",
                "plan_harmonized_hex": "5A8FB3",
                "material_basis": "蓝色透水沥青 / EPDM塑胶 / 蓝色艺术混凝土",
                "recommended_styles": ["waterfront_ecological", "lush_realistic_park", "flat_fresh_vector"],
            },
            "deep_sea_blue": {
                "name_cn": "沉稳海蓝绿道（林荫/湿地）",
                "real_world_hex": "2A5E94",
                "plan_harmonized_hex": "4D7296",
                "material_basis": "深海蓝彩色透水沥青",
                "recommended_styles": ["lush_realistic_park", "urban_hardscape", "luminous-nightscape"],
            },
            "haze_slate_blue": {
                "name_cn": "雾霾灰蓝慢跑道（低饱和住区）",
                "real_world_hex": "5B82A3",
                "plan_harmonized_hex": "7491A8",
                "material_basis": "低饱和灰蓝细颗粒塑胶或彩色沥青",
                "recommended_styles": ["pale_editorial", "residential_gray_green", "watercolor_handdrawn"],
            },
        },
    },
    "purple_track": {
        "name_cn": "紫色跑道（明确白色收边）",
        "aliases": ["紫色跑道", "紫跑道", "紫色绿道", "紫色慢跑道", "巴黎紫跑道", "purple", "purple_track", "violet_track"],
        "default_variant": "paris_lavender",
        "white_edging": dict(WHITE_EDGING_BASE),
        "variants": {
            "paris_lavender": {
                "name_cn": "巴黎奥运薰衣草紫跑道（明亮时尚）",
                "real_world_hex": "8473BD",
                "plan_harmonized_hex": "8B7FA8",
                "material_basis": "薰衣草紫预制塑胶 / EPDM慢跑面层",
                "recommended_styles": ["flat_fresh_vector", "urban_hardscape", "editorial_collage", "lush_realistic_park"],
            },
            "plum_violet_greenway": {
                "name_cn": "深梅紫生态绿道（林下耐看）",
                "real_world_hex": "6B466C",
                "plan_harmonized_hex": "785B78",
                "material_basis": "深紫色彩色沥青 / 透水混凝土",
                "recommended_styles": ["lush_realistic_park", "terrain_narrative", "luminous-nightscape"],
            },
            "morandi_gray_purple": {
                "name_cn": "莫兰迪灰紫绿道（克制滨江/住区）",
                "real_world_hex": "7C6E8A",
                "plan_harmonized_hex": "8A8094",
                "material_basis": "灰紫彩色沥青（参考广州紫泥堂环岛绿道）",
                "recommended_styles": ["pale_editorial", "residential_gray_green", "watercolor_handdrawn"],
            },
        },
    },
    "red_track": {
        "name_cn": "红色跑道（明确白色收边）",
        "aliases": ["红色跑道", "红跑道", "红色绿道", "红色慢跑道", "砖红跑道", "red", "red_track"],
        "default_variant": "classic_iron_red",
        "white_edging": dict(WHITE_EDGING_BASE),
        "variants": {
            "classic_iron_red": {
                "name_cn": "经典铁红/砖红慢跑道（最通用）",
                "real_world_hex": "B54A41",
                "plan_harmonized_hex": "B06A5E",
                "material_basis": "铁红塑胶EPDM / 红色彩色沥青",
                "recommended_styles": ["lush_realistic_park", "residential_gray_green", "traditional_garden"],
            },
            "coral_vibrant_red": {
                "name_cn": "活力珊瑚红跑道环（运动公园）",
                "real_world_hex": "D14E3E",
                "plan_harmonized_hex": "C26B5C",
                "material_basis": "高明度暖红塑胶跑道",
                "recommended_styles": ["urban_hardscape", "flat_fresh_vector", "editorial_collage"],
            },
            "ochre_terracotta_red": {
                "name_cn": "生态赭红/陶土红绿道（低饱和自然）",
                "real_world_hex": "A86855",
                "plan_harmonized_hex": "B58470",
                "material_basis": "暖陶土色透水沥青（衔接现有新城环路色带）",
                "recommended_styles": ["pale_editorial", "terrain_narrative", "watercolor_handdrawn"],
            },
        },
    },
    "gray_track": {
        "name_cn": "灰色跑道（明确白色收边）",
        "aliases": ["灰色跑道", "灰跑道", "灰色绿道", "灰色慢跑道", "沥青绿道", "黑灰绿道", "gray", "grey", "gray_track"],
        "default_variant": "charcoal_asphalt",
        "white_edging": dict(WHITE_EDGING_BASE),
        "variants": {
            "charcoal_asphalt": {
                "name_cn": "深炭灰沥青绿道（白边反差最强）",
                "real_world_hex": "4B5156",
                "plan_harmonized_hex": "63686B",
                "material_basis": "细粒深炭灰沥青混凝土配双侧高亮白实线收边",
                "recommended_styles": ["urban_hardscape", "lush_realistic_park", "waterfront_ecological"],
            },
            "mid_gray_permeable": {
                "name_cn": "中灰透水沥青慢跑道（通用现代）",
                "real_world_hex": "6D7276",
                "plan_harmonized_hex": "7E8385",
                "material_basis": "中灰透水沥青配白色双边实线与白色里程标",
                "recommended_styles": ["residential_gray_green", "pale_editorial", "waterfront_ecological"],
            },
            "warm_light_gray": {
                "name_cn": "浅暖灰生态慢行绿道",
                "real_world_hex": "969893",
                "plan_harmonized_hex": "A1A29D",
                "material_basis": "浅灰细骨料沥青或透水砼配加粗纯白双侧收边与路缘石",
                "recommended_styles": ["pale_editorial", "watercolor_handdrawn", "traditional_garden"],
            },
        },
    },
    "dual_lane_track": {
        "name_cn": "双色分流绿道（慢跑+骑行并行，白色收边）",
        "aliases": ["双色分流", "双色分流绿道", "双色绿道", "双色跑道", "人车分流绿道", "dual_lane", "dual_lane_track"],
        "default_variant": "blue_gray_split",
        "white_edging": dict(WHITE_EDGING_BASE, side_edge_style="triple_white_lines_outer_and_divider"),
        "variants": {
            "blue_gray_split": {
                "name_cn": "湖蓝骑行道 + 深灰步行道",
                "real_world_hex": "2E88C7",
                "secondary_real_world_hex": "5C6368",
                "plan_harmonized_hex": "5A8FB3",
                "secondary_plan_harmonized_hex": "757A7D",
                "material_basis": "蓝色彩色沥青并行灰沥青，外边与中缝均设纯白实线收边",
                "recommended_styles": ["waterfront_ecological", "urban_hardscape"],
            },
            "red_blue_split": {
                "name_cn": "砖红慢跑道 + 海蓝骑行道",
                "real_world_hex": "B54A41",
                "secondary_real_world_hex": "2E7BBF",
                "plan_harmonized_hex": "B06A5E",
                "secondary_plan_harmonized_hex": "5A8BB0",
                "material_basis": "红蓝双色塑胶或透水沥青并行，外侧与中缝全线白线收边",
                "recommended_styles": ["lush_realistic_park", "flat_fresh_vector"],
            },
        },
    },
}


def _sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _font(size: int, bold: bool = False):
    candidates = (
        [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"]
        if bold
        else [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"]
    )
    for fp in candidates:
        if Path(fp).exists():
            return ImageFont.truetype(fp, size)
    return ImageFont.load_default()


def _webp_data_uri(im: Image.Image, max_size: tuple[int, int]) -> str:
    copy = im.copy()
    copy.thumbnail(max_size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    copy.save(buf, format="WEBP", quality=84, method=4)
    return "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _hex_rgb(code: str) -> tuple[int, int, int]:
    h = code.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def curate_archive() -> list[dict]:
    staging_manifest = json.loads((STAGING / "staging_manifest.json").read_text("utf-8"))
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    records = []

    for staging_id, archive_id, domain, category, folder_rel, subcategory, view_type, title, notes, crop_frac in CURATED_REFS:
        if staging_id not in staging_manifest:
            raise FileNotFoundError(f"Missing staged image: {staging_id}")
        meta = staging_manifest[staging_id]
        src_path = Path(meta["path"])
        dest_dir = ARCHIVE_DIR / folder_rel
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / f"{archive_id}.jpg"

        with Image.open(src_path) as im:
            im = im.convert("RGB")
            if crop_frac:
                w, h = im.size
                box = (int(w * crop_frac[0]), int(h * crop_frac[1]), int(w * crop_frac[2]), int(h * crop_frac[3]))
                im = im.crop(box)
            im.save(dest_path, "JPEG", quality=93, subsampling=1)
            w, h = im.size

        rel_from_root = dest_path.relative_to(ROOT).as_posix()
        records.append({
            "id": archive_id,
            "domain": domain,
            "category": category,
            "subcategory": subcategory,
            "view_type": view_type,
            "title": title,
            "observed_features": notes,
            "image_file": rel_from_root,
            "image_sha256": _sha256(dest_path),
            "dimensions_px": [w, h],
            "source_url": meta["url"],
            "source_page": meta["page"],
            "use_policy": "仅供球场配色分区与绿道白色收边视觉意向参考，不作为本地贴图或抠图素材来源。",
        })
    return records


def build_overview_board(records: list[dict], domain: str, out_path: Path, title: str, subtitle: str, group_order: list[tuple[str, str, list[str]]]):
    """Generate a crisp high-resolution visual board grouped by category with color swatch chips."""
    card_w, card_h = 340, 210
    gap = 18
    pad_x = 44
    cols = 4
    board_w = pad_x * 2 + cols * card_w + (cols - 1) * gap

    f_h1 = _font(36, bold=True)
    f_sub = _font(18, bold=False)
    f_sec = _font(22, bold=True)
    f_cap = _font(15, bold=False)
    f_hex = _font(13, bold=True)

    y = 148
    by_cat = {}
    for rec in records:
        if rec["domain"] == domain:
            by_cat.setdefault(rec["category"], []).append(rec)

    sections = []
    for cat_key, cat_title, swatches in group_order:
        items = by_cat.get(cat_key, [])
        if not items:
            continue
        rows = math.ceil(len(items) / cols)
        sec_h = 62 + rows * (card_h + 52 + gap) + 18
        sections.append((cat_key, cat_title, swatches, items, y, sec_h))
        y += sec_h
    board_h = y + 36

    canvas = Image.new("RGB", (board_w, board_h), (247, 247, 243))
    draw = ImageDraw.Draw(canvas)

    draw.rectangle([0, 0, board_w, 124], fill=(34, 49, 44))
    draw.text((pad_x, 26), title, fill=(246, 248, 244), font=f_h1)
    draw.text((pad_x, 80), subtitle, fill=(196, 210, 203), font=f_sub)

    for cat_key, cat_title, swatches, items, sy, _ in sections:
        draw.line([(pad_x, sy), (board_w - pad_x, sy)], fill=(214, 217, 208), width=2)
        sec_label = f"{cat_title}（{len(items)} 张）"
        draw.text((pad_x, sy + 14), sec_label, fill=(31, 46, 41), font=f_sec)

        sx = board_w - pad_x
        for sw_hex in reversed(swatches):
            chip_w = 88
            sx -= chip_w
            rgb = _hex_rgb(sw_hex)
            draw.rounded_rectangle([sx, sy + 15, sx + chip_w - 8, sy + 43], radius=5, fill=rgb, outline=(185, 189, 182), width=1)
            lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
            txt_col = (28, 34, 32) if lum > 155 else (250, 250, 248)
            draw.text((sx + 10, sy + 21), f"#{sw_hex}", fill=txt_col, font=f_hex)
            sx -= 6

        if domain == "greenways_and_jogging_tracks" and swatches:
            rw, rh = 176, 24
            rx = sx - rw - 24
            ry = sy + 17
            draw.rectangle([rx, ry, rx + rw, ry + rh], fill=_hex_rgb(swatches[0]))
            draw.rectangle([rx, ry + 3, rx + rw, ry + 6], fill=(255, 255, 255))
            draw.rectangle([rx, ry + rh - 6, rx + rw, ry + rh - 3], fill=(255, 255, 255))
            for dx in range(rx + 12, rx + rw - 14, 22):
                draw.rectangle([dx, ry + rh // 2 - 1, dx + 11, ry + rh // 2 + 1], fill=(255, 255, 255))

        gy = sy + 62
        for idx, rec in enumerate(items):
            r = idx // cols
            c = idx % cols
            cx = pad_x + c * (card_w + gap)
            cy = gy + r * (card_h + 52 + gap)
            draw.rounded_rectangle([cx, cy, cx + card_w, cy + card_h + 46], radius=8, fill=(255, 255, 255), outline=(222, 224, 217), width=1)
            with Image.open(ROOT / rec["image_file"]) as im:
                im = im.convert("RGB")
                tw, th = card_w - 8, card_h - 8
                scale = max(tw / im.width, th / im.height)
                resized = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.Resampling.LANCZOS)
                left = (resized.width - tw) // 2
                top = (resized.height - th) // 2
                crop = resized.crop((left, top, left + tw, top + th))
                canvas.paste(crop, (cx + 4, cy + 4))
            label = rec["title"]
            if len(label) > 21:
                label = label[:20] + "…"
            draw.text((cx + 10, cy + card_h + 4), label, fill=(32, 44, 40), font=f_cap)
            sub_txt = f"{rec['id']}  {rec['dimensions_px'][0]}x{rec['dimensions_px'][1]}"
            draw.text((cx + 10, cy + card_h + 24), sub_txt, fill=(104, 114, 108), font=f_hex)

    canvas.save(out_path, "JPEG", quality=90, subsampling=1)


def build_html_guide(payload: dict, out_path: Path):
    """Build a portable single-file offline HTML visual browser with embedded WebP thumbnails."""
    embedded = []
    for rec in payload["reference_images"]:
        with Image.open(ROOT / rec["image_file"]) as im:
            thumb = _webp_data_uri(im.convert("RGB"), (560, 380))
        embedded.append(dict(rec, thumb=thumb))

    data_for_js = {
        "checked_at": payload["checked_at"],
        "sports_courts": payload["sports_courts"],
        "greenways_and_jogging_tracks": payload["greenways_and_jogging_tracks"],
        "reference_images": embedded,
    }
    blob = json.dumps(data_for_js, ensure_ascii=False).replace("</", "<\\/")

    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>球场固定配色与绿道慢跑道白色收边意向图鉴</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;background:#f5f5f0;color:#22312c;font:15px/1.6 "Microsoft YaHei","PingFang SC",sans-serif}}
header{{background:#22312c;color:#f5f6f2;padding:28px 32px}}
header h1{{margin:0 0 6px;font-size:26px;font-weight:650}}
header p{{margin:0;color:#c3d1ca;font-size:14px}}
main{{max-width:1400px;margin:0 auto;padding:22px 24px 56px}}
.tabs{{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:18px}}
.tabs button{{border:1px solid #cbd1c7;background:#fff;color:#2a3b35;padding:7px 14px;border-radius:6px;cursor:pointer;font:inherit;font-size:14px}}
.tabs button.active{{background:#2e4a40;color:#fff;border-color:#2e4a40}}
.section{{background:#fff;border:1px solid #e1e4db;border-radius:10px;padding:20px 22px;margin-bottom:20px}}
.section h2{{margin:0 0 6px;font-size:20px;color:#1f322c}}
.meta{{color:#5d6c65;font-size:13px;margin:0 0 14px}}
.presets{{display:grid;grid-template-columns:repeat(auto-fill,minmax(310px,1fr));gap:12px;margin-bottom:16px}}
.preset{{border:1px solid #e4e7de;border-radius:8px;padding:12px 14px;background:#fafbf8}}
.preset h3{{margin:0 0 8px;font-size:15px;color:#22342e}}
.swatches{{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}}
.sw{{display:inline-flex;align-items:center;gap:5px;border:1px solid #d5d9cf;border-radius:5px;padding:2px 7px;background:#fff;font-size:12px}}
.dot{{width:14px;height:14px;border-radius:3px;border:1px solid rgba(0,0,0,.18);display:inline-block}}
.ribbon{{height:28px;border-radius:5px;position:relative;margin:8px 0;overflow:hidden;border:1px solid rgba(0,0,0,.12)}}
.ribbon .edge-t,.ribbon .edge-b{{position:absolute;left:0;right:0;height:3px;background:#fff}}
.ribbon .edge-t{{top:4px}}.ribbon .edge-b{{bottom:4px}}
.ribbon .dash{{position:absolute;left:0;right:0;top:50%;height:2px;margin-top:-1px;background:repeating-linear-gradient(90deg,#fff 0 18px,transparent 18px 34px)}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(290px,1fr));gap:14px}}
.card{{border:1px solid #e2e5dc;border-radius:8px;overflow:hidden;background:#fff;display:flex;flex-direction:column}}
.card img{{width:100%;height:200px;object-fit:cover;display:block;background:#e8eae4}}
.card .body{{padding:11px 13px;flex:1;display:flex;flex-direction:column;gap:5px}}
.card .title{{font-weight:600;font-size:14px;color:#1e2f29}}
.card .note{{font-size:13px;color:#4f5f58}}
.card .foot{{margin-top:auto;font-size:12px;color:#73827b;display:flex;justify-content:space-between;gap:8px}}
.card a{{color:#2b6c63;text-decoration:none}}
.card a:hover{{text-decoration:underline}}
</style>
</head>
<body>
<header>
  <h1>球场固定配色与绿道慢跑道白色收边意向图鉴</h1>
  <p>共收录 {len(embedded)} 张经逐张核验的无水印实景与俯视意向图，覆盖 8 类标准运动球场固定配色方案与蓝、紫、红、灰四色明确白色收边绿道体系。</p>
</header>
<main>
  <div class="tabs" id="tabs"></div>
  <div id="content"></div>
</main>
<script type="application/json" id="payload">{blob}</script>
<script>
const data = JSON.parse(document.getElementById('payload').textContent);
const tabsEl = document.getElementById('tabs');
const contentEl = document.getElementById('content');

const FILTERS = [
  ['all', '全部意向图'],
  ['courts', '全部球场配色'],
  ['tracks', '全部四色绿道跑道'],
  ['basketball', '篮球场'],
  ['tennis', '网球场'],
  ['badminton', '羽毛球场'],
  ['volleyball', '排球场'],
  ['pickleball', '匹克球场'],
  ['football_futsal', '足球场/五人制'],
  ['table_tennis', '乒乓球场'],
  ['gateball', '门球场'],
  ['multi_court', '综合球场与彩平'],
  ['blue_track', '蓝色跑道'],
  ['purple_track', '紫色跑道'],
  ['red_track', '红色跑道'],
  ['gray_track', '灰色跑道'],
  ['dual_lane_track', '双色分流绿道'],
];

let active = 'all';

function el(tag, cls, txt) {{
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (txt !== undefined) n.textContent = txt;
  return n;
}}

function swatch(label, hex) {{
  const s = el('span', 'sw');
  const d = el('span', 'dot');
  d.style.background = '#' + hex;
  s.appendChild(d);
  s.appendChild(document.createTextNode(label + ' #' + hex));
  return s;
}}

function renderCards(items) {{
  const g = el('div', 'grid');
  for (const r of items) {{
    const c = el('article', 'card');
    const im = el('img');
    im.src = r.thumb;
    im.alt = r.title;
    c.appendChild(im);
    const b = el('div', 'body');
    b.appendChild(el('div', 'title', r.title));
    b.appendChild(el('div', 'note', r.observed_features));
    const f = el('div', 'foot');
    f.appendChild(el('span', '', r.id + ' · ' + r.dimensions_px[0] + 'x' + r.dimensions_px[1]));
    const a = el('a', '', '来源页');
    a.href = r.source_page;
    a.target = '_blank';
    a.rel = 'noopener';
    f.appendChild(a);
    b.appendChild(f);
    c.appendChild(b);
    g.appendChild(c);
  }}
  return g;
}}

function render() {{
  tabsEl.innerHTML = '';
  for (const [k, label] of FILTERS) {{
    const b = el('button', k === active ? 'active' : '', label);
    b.onclick = () => {{ active = k; render(); }};
    tabsEl.appendChild(b);
  }}
  contentEl.innerHTML = '';
  const showCourts = active === 'all' || active === 'courts' || active in data.sports_courts || active === 'multi_court';
  const showTracks = active === 'all' || active === 'tracks' || active in data.greenways_and_jogging_tracks;

  if (showCourts) {{
    for (const [ck, spec] of Object.entries(data.sports_courts)) {{
      if (active !== 'all' && active !== 'courts' && active !== ck) continue;
      const sec = el('section', 'section');
      sec.appendChild(el('h2', '', spec.name_cn + '固定配色'));
      sec.appendChild(el('p', 'meta', '标线颜色 #' + spec.marking_spec.line_color + ' · 标准线宽 ' + spec.marking_spec.physical_width_cm + 'cm · 彩平图面建议线宽 ' + spec.marking_spec.plan_graphic_width_m + 'm'));
      const ps = el('div', 'presets');
      for (const [pk, p] of Object.entries(spec.presets)) {{
        const box = el('div', 'preset');
        box.appendChild(el('h3', '', p.name_cn));
        const swReal = el('div', 'swatches');
        swReal.appendChild(swatch('实景内场', p.real_world_hex.inner_court));
        swReal.appendChild(swatch('实景外围', p.real_world_hex.outer_apron));
        if (p.real_world_hex.accent_zone !== p.real_world_hex.inner_court) swReal.appendChild(swatch('实景分区', p.real_world_hex.accent_zone));
        box.appendChild(swReal);
        const swPlan = el('div', 'swatches');
        swPlan.appendChild(swatch('彩平内场', p.plan_harmonized_hex.inner_court));
        swPlan.appendChild(swatch('彩平外围', p.plan_harmonized_hex.outer_apron));
        if (p.plan_harmonized_hex.accent_zone !== p.plan_harmonized_hex.inner_court) swPlan.appendChild(swatch('彩平分区', p.plan_harmonized_hex.accent_zone));
        box.appendChild(swPlan);
        box.appendChild(el('div', 'note', p.zoning_note));
        ps.appendChild(box);
      }}
      sec.appendChild(ps);
      sec.appendChild(renderCards(data.reference_images.filter(r => r.category === ck)));
      contentEl.appendChild(sec);
    }}
    if (active === 'all' || active === 'courts' || active === 'multi_court') {{
      const items = data.reference_images.filter(r => r.category === 'multi_court');
      const sec = el('section', 'section');
      sec.appendChild(el('h2', '', '综合运动场群与彩平总图参考'));
      sec.appendChild(el('p', 'meta', '用于对照多球场并置时的冷暖协调关系、与绿地和慢跑环线的统筹层次。'));
      sec.appendChild(renderCards(items));
      contentEl.appendChild(sec);
    }}
  }}

  if (showTracks) {{
    for (const [tk, spec] of Object.entries(data.greenways_and_jogging_tracks)) {{
      if (active !== 'all' && active !== 'tracks' && active !== tk) continue;
      const sec = el('section', 'section');
      sec.appendChild(el('h2', '', spec.name_cn));
      sec.appendChild(el('p', 'meta', spec.white_edging.rendering_note));
      const ps = el('div', 'presets');
      for (const [vk, v] of Object.entries(spec.variants)) {{
        const box = el('div', 'preset');
        box.appendChild(el('h3', '', v.name_cn));
        const rib = el('div', 'ribbon');
        rib.style.background = v.secondary_plan_harmonized_hex
          ? 'linear-gradient(180deg, #' + v.plan_harmonized_hex + ' 0 50%, #' + v.secondary_plan_harmonized_hex + ' 50% 100%)'
          : '#' + v.plan_harmonized_hex;
        rib.appendChild(el('div', 'edge-t'));
        rib.appendChild(el('div', 'edge-b'));
        rib.appendChild(el('div', 'dash'));
        box.appendChild(rib);
        const sw = el('div', 'swatches');
        sw.appendChild(swatch('实景色', v.real_world_hex));
        sw.appendChild(swatch('彩平协调色', v.plan_harmonized_hex));
        sw.appendChild(swatch('白色收边', 'FFFFFF'));
        box.appendChild(sw);
        box.appendChild(el('div', 'note', v.material_basis));
        ps.appendChild(box);
      }}
      sec.appendChild(ps);
      sec.appendChild(renderCards(data.reference_images.filter(r => r.category === tk)));
      contentEl.appendChild(sec);
    }}
  }}
}}
render();
</script>
</body>
</html>
"""
    out_path.write_text(doc, "utf-8")


def assign_board_styles(payload):
    from style_asset_cases import SITE_DEFAULTS
    for field, choices in [('sports_courts','presets'), ('greenways_and_jogging_tracks','variants')]:
        for family in payload[field].values():
            for record in family[choices].values():
                owners=record['recommended_styles']
                record['recommended_styles']=[key for key,site in SITE_DEFAULTS.items() if site in owners or key in owners]


def main():
    configure_utf8_stdio()
    records = curate_archive()
    today = date.today().isoformat()

    by_domain = {}
    by_category = {}
    for r in records:
        by_domain[r["domain"]] = by_domain.get(r["domain"], 0) + 1
        by_category[r["category"]] = by_category.get(r["category"], 0) + 1

    archive_payload = {
        "version": "1.0.0",
        "checked_at": today,
        "summary": {
            "total_images": len(records),
            "by_domain": by_domain,
            "by_category": by_category,
        },
        "usage_policy": "全部意向图均经逐张人工目视筛查确认无商业图库水印且色系准确，仅用于球场固定配色与绿道白色收边的视觉对照及参数校验。",
        "records": records,
    }
    ARCHIVE_CATALOG.write_text(json.dumps(archive_payload, ensure_ascii=False, indent=2) + "\n", "utf-8")

    courts_spec = json.loads(json.dumps(SPORTS_COURT_SPECS, ensure_ascii=False))
    for ck, entry in courts_spec.items():
        entry["reference_ids"] = [r["id"] for r in records if r["category"] == ck]

    tracks_spec = json.loads(json.dumps(GREENWAY_TRACK_SPECS, ensure_ascii=False))
    for tk, entry in tracks_spec.items():
        entry["reference_ids"] = [r["id"] for r in records if r["category"] == tk]

    ref_payload = {
        "version": "1.0.0",
        "checked_at": today,
        "archive_dir": "分析成果/球场与绿道意向图",
        "archive_catalog": "分析成果/球场与绿道意向图/catalog.json",
        "html_guide": "references/courts-and-greenways-guide.html",
        "counts": {
            "sport_court_types": len(courts_spec),
            "court_presets": sum(len(v["presets"]) for v in courts_spec.values()),
            "track_color_families": 4,
            "track_categories_with_dual": len(tracks_spec),
            "track_variants": sum(len(v["variants"]) for v in tracks_spec.values()),
            "verified_reference_images": len(records),
        },
        "white_edging_standard": WHITE_EDGING_BASE,
        "sports_courts": courts_spec,
        "greenways_and_jogging_tracks": tracks_spec,
        "reference_images": records,
    }
    assign_board_styles(ref_payload)
    REF_JSON.write_text(json.dumps(ref_payload, ensure_ascii=False, indent=2) + "\n", "utf-8")

    build_overview_board(
        records,
        "sports_courts",
        ARCHIVE_DIR / "总览分类图板-球场固定配色.jpg",
        "景观彩平 · 各类球场固定配色意向图分类总览",
        "涵盖篮球、网球、羽毛球、排球、匹克球、足球/五人制、乒乓球、门球及综合运动场群，标注彩平协调色值（HEX）",
        [
            ("basketball", "01 篮球场", ["5A8C6E", "A86359", "4A7BA3", "D6B46A"]),
            ("tennis", "02 网球场（美网蓝绿 / 澳网双蓝 / 传统双绿 / 法网红土）", ["517CA3", "58896D", "7CA8C9", "B86E54"]),
            ("badminton", "03 羽毛球场", ["548A78", "467162", "A9655E", "5A86AD"]),
            ("volleyball", "04 排球场", ["CC7E56", "548BB8", "6E91B5", "AD766B"]),
            ("pickleball", "05 匹克球场（含厨房区三区撞色）", ["4C76A3", "84B6CF", "5F8E6A"]),
            ("football_futsal", "06 足球场与五人制（双绿条纹草坪）", ["5B8449", "759B5D", "AD6C62"]),
            ("table_tennis", "07 乒乓球场", ["A86B63", "4872A1", "AEB0AB"]),
            ("gateball", "08 门球场（草绿内场+砖红通道）", ["5C8E62", "B0685A", "FFFFFF"]),
            ("multi_court", "09 综合运动场群与彩平总图参考", ["5A8C6E", "517CA3", "B06A5E"]),
        ],
    )

    build_overview_board(
        records,
        "greenways_and_jogging_tracks",
        ARCHIVE_DIR / "总览分类图板-绿道慢跑道白色收边.jpg",
        "景观彩平 · 绿道与慢跑道四色系（明确白色收边）分类总览",
        "蓝色、紫色、红色、灰色四大跑道色系及双色分流绿道，全线强调用纯白(#FFFFFF)连续实线明确收边",
        [
            ("blue_track", "01 蓝色跑道（湖蓝 / 深海蓝 / 雾霾蓝）", ["5A8FB3", "4D7296", "7491A8", "FFFFFF"]),
            ("purple_track", "02 紫色跑道（巴黎薰衣草紫 / 深梅紫 / 莫兰迪灰紫）", ["8B7FA8", "785B78", "8A8094", "FFFFFF"]),
            ("red_track", "03 红色跑道（经典铁红 / 珊瑚红 / 生态赭红）", ["B06A5E", "C26B5C", "B58470", "FFFFFF"]),
            ("gray_track", "04 灰色跑道（深炭灰 / 中灰 / 浅暖灰沥青）", ["63686B", "7E8385", "A1A29D", "FFFFFF"]),
            ("dual_lane_track", "05 双色分流绿道（慢跑与骑行并行白线收边）", ["5A8FB3", "757A7D", "B06A5E", "FFFFFF"]),
        ],
    )

    build_html_guide(ref_payload, REF_HTML)

    print(json.dumps({
        "archived_images": len(records),
        "by_category": by_category,
        "archive_catalog": str(ARCHIVE_CATALOG),
        "reference_json": str(REF_JSON),
        "html_guide": str(REF_HTML),
        "boards": [
            str(ARCHIVE_DIR / "总览分类图板-球场固定配色.jpg"),
            str(ARCHIVE_DIR / "总览分类图板-绿道慢跑道白色收边.jpg"),
        ],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
