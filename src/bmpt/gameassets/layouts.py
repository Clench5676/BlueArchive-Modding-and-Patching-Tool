"""Export NGUI prefab trees with widget, transform, and button-state metadata."""

from __future__ import annotations

import logging
import math
from typing import Any

from UnityPy.environment import Environment
from UnityPy.files import ObjectReader

from .errors import AssetNotFound
from .unity import reference, ref_key

logger = logging.getLogger(__name__)

# The game's buttons (MXButton) carry no NGUI UIButtonColor colours, and no prefab has a UIButton or UIButtonColor:
# a disabled or locked button is a node of its own (its sprites tinted, often with a lock) that one of these
# controllers shows in place of the normal one. Exported as "states": each field's node, as a path relative to the
# controller's node ("" for the node itself; None when unset, in another file or outside the controller's node).
STATE_FIELDS = {
    "OpenConditionButtonController": ("Enable", "Disable", "Prohibited"),
    "UIButtonEnableSwitch": ("enableButton", "disableButton"),
    "MXDualStateButton": ("NormalButton", "DisabledButton"),
    "ButtonActivator": ("activeObject", "inactiveObject", "button", "contentsLockObject"),
}


def _color(value: dict) -> str:
    """Format a Unity colour as the "#rrggbb/a.aa" string the web UI reads."""
    return "#%02x%02x%02x/%.2f" % (
        round(value["r"] * 255),
        round(value["g"] * 255),
        round(value["b"] * 255),
        value["a"],
    )


def _gradient(tree: dict) -> list[str] | None:
    """Return a widget's vertical gradient, top colour first, or None when NGUI draws none."""
    if not tree.get("mApplyGradient"):
        return None
    return [_color(tree[key]) for key in ("mGradientTop", "mGradientBottom")]


def _widget(obj: ObjectReader, tree: dict, names: dict[str, str], scripts: dict) -> dict:
    script = tree.get("m_Script", {})
    cls = scripts.get(script.get("m_PathID")) if not script.get("m_FileID") else None
    widget = {"className": cls}
    if "mSpriteName" in tree:
        widget.update(
            className=cls or "UISprite",
            spriteName=tree["mSpriteName"],
            atlas=names.get(ref_key(*reference(obj, tree["mAtlas"]))),
            type=tree["mType"],
            flip=tree["mFlip"],
            inclineAngle=tree.get("inclineAngle"),
            fillDirection=tree.get("mFillDirection"),
            fillAmount=tree.get("mFillAmount"),
            fillCenter=tree.get("mFillCenter"),
        )
        gradient = _gradient(tree)
        if gradient:
            widget["gradient"] = gradient
    if "mTexture" in tree and "mWidth" in tree:
        pointer = tree["mTexture"]
        cab, pid = reference(obj, pointer)
        fallback = ("self" if not pointer["m_FileID"] else cab, pid)
        widget.update(cls=cls or "UITexture", texture=names.get(ref_key(cab, pid), str(fallback)))
    if "mText" in tree:
        widget.update(
            text=tree["mText"][:60],
            fontSize=tree.get("mFontSize"),
            overflow=tree.get("mOverflow"),
            alignment=tree.get("mAlignment"),
            spacingX=tree.get("mFloatSpacingX") if tree.get("mUseFloatSpacing") else tree.get("mSpacingX"),
            effectStyle=tree.get("mEffectStyle"),
        )
        if tree.get("IsBold"):
            widget["bold"] = True
        gradient = _gradient(tree)
        if gradient:
            widget["gradient"] = gradient
        effect_color = tree.get("mEffectColor")
        if effect_color:
            widget["effectColor"] = _color(effect_color)
        distance = tree.get("mEffectDistance")
        if distance:
            widget["effectDistance"] = [distance["x"], distance["y"]]
    if "mWidth" in tree:
        color = tree.get("mColor")
        widget.update(
            width=tree["mWidth"],
            height=tree["mHeight"],
            pivot=tree.get("mPivot"),
            depth=tree.get("mDepth"),
            color=_color(color) if color else None,
        )
        anchors = {
            key: [tree[key]["relative"], tree[key]["absolute"]]
            for key in ("leftAnchor", "rightAnchor", "bottomAnchor", "topAnchor")
            if tree.get(key, {}).get("target", {}).get("m_PathID")
        }
        if anchors:
            widget["anchors"] = anchors
    if cls in ("UIGrid", "UITable") or "cellWidth" in tree:
        widget.update(
            {
                key: tree.get(key)
                for key in ("cellWidth", "cellHeight", "maxPerLine", "arrangement", "columns", "padding")
            }
        )
    if cls and cls.startswith("Tween") and "duration" in tree:
        # an NGUI tweener: what it animates from and to (a number, a vector or a colour as a list), how long, after what
        # delay, its style (0 once, 1 loop, 2 ping-pong) and method (0 linear, 1 ease in, ...)
        def value(v: Any) -> Any:
            return [v[k] for k in ("x", "y", "z", "r", "g", "b", "a") if k in v] if isinstance(v, dict) else v

        widget["tween"] = {
            "from": value(tree.get("from")),
            "to": value(tree.get("to")),
            "duration": tree.get("duration"),
            "delay": tree.get("delay"),
            "style": tree.get("style"),
            "method": tree.get("method"),
        }
    if cls is None and "mSpriteName" not in tree and "mTexture" not in tree:
        widget["keys"] = [key for key in tree if key not in ("m_GameObject", "m_Enabled", "m_Script", "m_Name")][:8]
    return widget


def export_layout(env: Environment, root: str, names: dict[str, str], *, effects: dict | None = None) -> dict:
    """Return a prefab root with ordered children and rounded widget transforms.

    Args:
        env: Loaded prefab environment containing GameObjects, transforms, scripts, and widgets.
        root: Exact name of the top-level GameObject to export.
        names: CAB/path-ID keys mapped to atlas and texture names used by widget references.
        effects: Optional selected-card particle descriptions indexed by GameObject path ID.

    Raises:
        AssetNotFound: No top-level GameObject has the requested name.
    """
    objects = list(env.objects)
    gos, transforms, scripts, components = {}, {}, {}, {}
    owners = {}  # path id of a GameObject, Transform or MonoBehaviour -> its GameObject's path id
    for obj in objects:
        if obj.type.name == "GameObject":
            gos[obj.path_id] = obj.read()
            owners[obj.path_id] = obj.path_id
        elif obj.type.name in ("Transform", "RectTransform"):
            transform = obj.read()
            transforms[transform.m_GameObject.path_id] = transform
            owners[obj.path_id] = transform.m_GameObject.path_id
        elif obj.type.name == "MonoScript":
            scripts[obj.path_id] = obj.read().m_ClassName
    controllers = []
    for obj in objects:
        if obj.type.name != "MonoBehaviour":
            continue
        try:
            tree = obj.read_typetree()
        except (ValueError, TypeError):
            logger.debug("Cannot read prefab component %s", obj.path_id, exc_info=True)
            continue
        gid = tree.get("m_GameObject", {}).get("m_PathID")
        owners[obj.path_id] = gid
        widget = _widget(obj, tree, names, scripts)
        components.setdefault(gid, []).append(widget)
        if widget["className"] in STATE_FIELDS:
            controllers.append((gid, widget, tree))
    parents = {
        gid: owners.get(transform.m_Father.path_id)
        for gid, transform in transforms.items()
        if transform.m_Father.path_id
    }

    def relative(base: int, pointer: dict) -> str | None:
        """The path from node `base` down to the node a pointer names, or None outside it or unset."""
        if pointer.get("m_FileID") or not pointer.get("m_PathID"):
            return None
        gid, parts = owners.get(pointer["m_PathID"]), []
        while gid in gos and gid != base:
            parts.append(gos[gid].m_Name)
            gid = parents.get(gid)
        return "/".join(reversed(parts)) if gid == base else None

    # References are resolved once every component is read: a controller may name a component read after it.
    for gid, widget, tree in controllers:
        widget["states"] = {field: relative(gid, tree.get(field) or {}) for field in STATE_FIELDS[widget["className"]]}

    def node(gid: int) -> dict:
        game_object, transform = gos[gid], transforms[gid]
        q = transform.m_LocalRotation
        rotation = math.degrees(2 * math.atan2(q.z, q.w)) if abs(q.w) > 1e-6 or abs(q.z) > 1e-6 else 0
        result = {
            "name": game_object.m_Name,
            "active": bool(game_object.m_IsActive),
            "localPosition": [round(transform.m_LocalPosition.x, 1), round(transform.m_LocalPosition.y, 1)],
            "scale": [round(transform.m_LocalScale.x, 3), round(transform.m_LocalScale.y, 3)],
            "localRotationZDegrees": round(rotation, 2),
            "widgets": components.get(gid, []),
        }
        if effects and gid in effects:
            result["frameEffect"] = effects[gid]
        children = [node(child.read().m_GameObject.path_id) for child in transform.m_Children]
        if children:
            result["children"] = children
        return result

    for gid, transform in transforms.items():
        if not transform.m_Father.path_id and gos[gid].m_Name == root:
            return node(gid)
    raise AssetNotFound(root)


def subtree(tree: dict, subpath: str) -> dict:
    """Select an exact, slash-separated child path relative to a prefab root.

    Args:
        tree: Exported prefab root containing named children.
        subpath: Child names separated by slashes; an empty path selects the root.

    Raises:
        AssetNotFound: A named child is absent along the path.
    """
    for part in filter(None, subpath.split("/")):
        tree = next((child for child in tree.get("children", []) if child["name"] == part), None)
        if tree is None:
            raise AssetNotFound(subpath)
    return tree
