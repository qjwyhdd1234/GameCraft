"""Bounded, editable forest proposals built by the map editor, without global light changes."""
from __future__ import annotations

import re

REGION = [-40, -40, 40, 40]  # same area as CreatorWorkbenchPane
_FOREST = re.compile(r"森林|树林|松林|林地|林子|(?:一片|一批|一排|一组|很多|多棵|几棵|一些|几排)(?:松|大)?树|\b(?:forest|grove|woodland|trees)\b", re.I)
_BUILD = re.compile(r"变|变成|生成|造|建|布置|加|种|来一片|做|摆|放|铺|设计|创建|改成|弄|长出|create|make|plant|add|build|turn|generate", re.I)
_EXCLUDE = re.compile(r"不要|不想|别|不用|不需要|撤销|移除|删除|只调|只改|怎么|如何|能不能|[?？]|图片|效果图|概念图|贴图|壁纸|脚本|任务|玩法|音效|背景音乐|do not|don't|remove|delete", re.I)
_DENSER = re.compile(r"^(?:请|帮我|把|让|将|这些|这片|刚才的|树木|树林|树|森林|再|更|稍微|种|变得|变|加)*密(?:集)?(?:点|一些|一点|些|一点点)?(?:吧|儿)?[。！!]*$")


def wants_forest(text: str) -> bool:
    text = text.strip()
    if not _FOREST.search(text) or _EXCLUDE.search(text):
        return False
    # Keep purely aesthetic requests and edits to a single existing tree separate.
    if re.search(r"(氛围|灯光|光照|光影|光线|滤镜|背景色|亮度|有雾|雾气|色调|味道|风格|感觉|lighting|mood)", text, re.I):
        return False
    if re.search(r"(建模|模型|草稿|单棵|这棵|这个树|这棵树|森林树|经验库|细化|重做这|修改这|stageTitle|workbench)", text, re.I):
        return False
    if re.fullmatch(r"(?:我想要|想要|要)?(?:一片)?(?:森林|树林|松林)[。！!]*", text):
        return True
    # "在森林里造桥" describes a location, not a request for another forest.
    for match in _FOREST.finditer(text):
        if not _BUILD.search(text[:match.start()]):
            continue
        if re.match(r"(?:里|中|内|旁|边|附近|入口|深处|小屋|道路|小路|营地|的|\s+(?:house|cabin|path|road|bridge)\b)", text[match.end():], re.I):
            continue
        return True
    return False


def denser(text: str) -> bool:
    return bool(_DENSER.fullmatch(re.sub(r"\s+", "", text)))


def options():
    choices = [
        ("A", "疏朗松林", "分层松冠，林间留白", 16, 10, ["#254f42", "#518c62", "#a9c798"]),
        ("B", "春日阔叶林", "圆形树冠，嫩绿枝叶", 26, 8, ["#498858", "#84b942", "#c7e990"]),
        ("C", "萤光密林", "青蓝树冠，枝间点缀荧光果实", 36, 7, ["#134652", "#318f98", "#8affde"]),
    ]
    return [dict(key=k, title=title, category="layout", tagline=tag, swatches=palette,
                 deltas=[f"最多 {n} 棵", f"间距至少 {space} 格", "中心 80 × 80 格"],
                 canLivePreview=False, treeCount=n, spacing=space,
                 specSummary=f"{title}，{tag}。地图中心最多 {n} 棵，避让已锁定对象和登记道路。")
            for k, title, tag, n, space, palette in choices]
