# -*- coding: utf-8 -*-
"""馒头卡市（/api/mteam/cards/*）HTTP GET & POST 路由处理器。"""


def _configure(srv):
    srv.mteam_cards.configure(
        key_getter=lambda: srv.MTEAM_API_KEY,
        hosts_getter=lambda: srv.MTEAM_HOSTS,
    )


def handle_get(handler, path, qs, srv) -> bool:
    """处理 /api/mteam/cards/* 的 GET 请求；命中返回 True，否则 False。"""
    if path == "/api/mteam/cards/overview":
        try:
            _configure(srv)
            force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
            handler._json(srv.mteam_cards.get_overview(force=force))
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    if path == "/api/mteam/cards/inventory":
        try:
            _configure(srv)
            page = int((qs.get("page") or ["1"])[0] or 1)
            size = int((qs.get("size") or ["50"])[0] or 50)
            rarity = (qs.get("rarity") or [""])[0]
            kw = (qs.get("keyword") or [""])[0]
            only_tr = (qs.get("only_tradeable") or [""])[0] in ("1", "true", "yes")
            force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
            handler._json(
                srv.mteam_cards.get_inventory(
                    page=page,
                    size=size,
                    rarity=rarity,
                    keyword=kw,
                    only_tradeable=only_tr,
                    force=force,
                )
            )
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    if path == "/api/mteam/cards/market":
        try:
            _configure(srv)
            page = int((qs.get("page") or ["1"])[0] or 1)
            size = int((qs.get("size") or ["50"])[0] or 50)
            rarity = (qs.get("rarity") or [""])[0]
            kw = (qs.get("keyword") or [""])[0]
            sort = (qs.get("sort") or [""])[0]
            side = (qs.get("side") or [""])[0]
            force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
            handler._json(
                srv.mteam_cards.get_market(
                    page=page,
                    size=size,
                    rarity=rarity,
                    keyword=kw,
                    sort=sort,
                    side=side,
                    force=force,
                )
            )
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    if path == "/api/mteam/cards/orderbook":
        try:
            _configure(srv)
            fid = (qs.get("filmId") or [""])[0]
            rar = (qs.get("rarity") or [""])[0]
            prov = (qs.get("provenance") or ["real"])[0] or "real"
            force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
            handler._json(srv.mteam_cards.get_orderbook(fid, rar, prov, force=force))
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    if path == "/api/mteam/cards/myorders":
        try:
            _configure(srv)
            page = int((qs.get("page") or ["1"])[0] or 1)
            size = int((qs.get("size") or ["50"])[0] or 50)
            force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
            handler._json(srv.mteam_cards.get_my_orders(page=page, size=size, force=force))
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    if path == "/api/mteam/cards/batch-status":
        handler._json({"ok": True, "batch": srv.mteam_cards.get_batch_status()})
        return True

    if path == "/api/mteam/cards/rarity-avg":
        try:
            _configure(srv)
            raw_r = (qs.get("rarities") or [""])[0]
            rars = [x.strip().upper() for x in raw_r.split(",") if x.strip()] if raw_r else None
            force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
            handler._json(srv.mteam_cards.get_rarity_floors(rarities=rars, force=force))
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    return False


def handle_post(handler, path, payload, srv) -> bool:
    """处理 /api/mteam/cards/* 的 POST 请求；命中返回 True，否则 False。"""
    if path == "/api/mteam/cards/sell":
        try:
            _configure(srv)
            res = srv.mteam_cards.sell_card(payload.get("cardId"), payload.get("netPrice"))
            handler._json(res)
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    if path == "/api/mteam/cards/sell-batch":
        try:
            _configure(srv)
            res = srv.mteam_cards.start_batch_sell(
                payload.get("items") or [],
                undercut=payload.get("undercut", 0),
            )
            handler._json(res)
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 409)
        return True

    if path == "/api/mteam/cards/reprice-batch":
        try:
            _configure(srv)
            res = srv.mteam_cards.start_batch_reprice(
                payload.get("orders") or [],
                undercut=payload.get("undercut", 0),
            )
            handler._json(res)
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 409)
        return True

    if path == "/api/mteam/cards/batch-stop":
        handler._json(srv.mteam_cards.stop_batch_sell())
        return True

    if path == "/api/mteam/cards/buy":
        try:
            _configure(srv)
            res = srv.mteam_cards.buy_card(
                payload.get("filmId"),
                payload.get("rarity"),
                payload.get("price"),
                provenance=payload.get("provenance") or "real",
                order_id=payload.get("orderId") or 0,
            )
            handler._json(res)
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    if path == "/api/mteam/cards/cancel":
        try:
            _configure(srv)
            res = srv.mteam_cards.cancel_order(payload.get("orderId"))
            handler._json(res)
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    return False
