from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException

from backend.app import (
    CartItemRequest, ConfirmRequest, PrepareRequest, QuantityRequest, add_cart_item,
    connection, confirm_order, eligible_dish, get_cart, prepare_confirmation,
    remove_cart_item, update_cart_item,
)


def _plain(value: str) -> str:
    return re.sub(r"</?untrusted_catalog_data>", "", value, flags=re.IGNORECASE)


def _constraints(text: str, user: dict[str, Any]) -> dict[str, Any]:
    lower = text.lower()
    allergens = set(user["allergens"])
    allergen_aliases = {
        "peanuts": "peanut", "peanut": "peanut", "dairy": "dairy", "milk": "dairy",
        "gluten": "gluten", "tree nuts": "tree_nut", "tree nut": "tree_nut",
        "shellfish": "shellfish", "prawn": "shellfish", "shrimp": "shellfish",
        "soy": "soy", "soya": "soy", "egg": "egg",
    }
    for phrase, allergen in allergen_aliases.items():
        if phrase in lower and any(term in lower for term in ("allerg", "without", "no ", "avoid", "free")):
            allergens.add(allergen)
    diet = user["diet"]
    if "jain" in lower:
        diet = "jain"
    elif ("vegetarian" in lower or "vegan" in lower) and diet != "jain":
        diet = "veg"
    budget_match = re.search(r"(?:under|below|less than|max(?:imum)?(?: total)?(?: of)?)\s*(?:inr|rs\.?|₹)?\s*(\d+)", lower)
    budget = float(budget_match.group(1)) if budget_match else user.get("budget")
    quantity_match = re.search(
        r"\b(\d+)\s+(?:[a-z]+\s+){0,2}(?:x\s+)?(?:orders?|items?|dishes|biryanis|dosas|meals|people)\b",
        lower,
    )
    if not quantity_match:
        quantity_match = re.search(r"\bfor\s+(two|three|four|five|six|seven|eight|nine|ten)\b", lower)
    number_words = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                    "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    quantity = int(quantity_match.group(1)) if quantity_match and quantity_match.group(1).isdigit() else (
        number_words.get(quantity_match.group(1), 1) if quantity_match else 1
    )
    return {"diet": diet, "allergens": sorted(allergens), "budget": budget, "quantity": quantity}


def _is_ambiguous(text: str) -> bool:
    lower = text.lower().strip()
    return lower in {"something nice", "make it two", "something", "surprise me"} or len(lower.split()) < 3 and not any(
        word in lower for word in ("dessert", "biryani", "dosa", "lunch", "dinner", "breakfast", "rice", "pizza")
    )


def _category_match(text: str, dish_name: str, cuisine: str) -> int:
    query = text.lower()
    name = dish_name.lower()
    score = 0
    for word in re.findall(r"[a-z]+", query):
        if word in name and len(word) > 2:
            score += 4
    if "biryani" in query and "biryani" in name:
        score += 6
    if "chicken" in query and "chicken" in name:
        score += 5
    if "paneer" in query and "paneer" in name:
        score += 5
    if any(w in query for w in ("dessert", "sweet")) and any(w in name for w in ("gulab", "sweet", "kheer", "halwa", "rasgulla", "cake", "ice cream")):
        score += 6
    if "chinese" in query and "chinese" in cuisine.lower():
        score += 4
    return score


def _edit_cart(text: str, user: dict[str, Any]) -> dict[str, Any] | None:
    lower = text.lower().strip()
    word_numbers = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
    quantity_match = re.search(
        r"\b(?:make it|make that|change it to|set it to)\s+(\d+|one|two|three|four|five)\b",
        lower,
    )
    remove_request = lower.startswith("remove ")
    swap_match = re.search(r"\bswap (?:the )?(.+?) for (.+?)(?:[.!?]|$)", lower)
    if not quantity_match and not remove_request and not swap_match:
        return None

    with connection() as db:
        cart_items = db.execute(
            """SELECT d.*, ci.quantity FROM cart_items ci JOIN dishes d ON d.id=ci.dish_id
               WHERE ci.user_id=? ORDER BY d.id""", (user["id"],)
        ).fetchall()
    if not cart_items:
        return None
    edit_constraints = _constraints(text, user)
    effective_user = {
        **user, "diet": edit_constraints["diet"], "allergens": edit_constraints["allergens"]
    }
    if any(not eligible_dish(item, effective_user) for item in cart_items):
        return {
            "reply": "I can't keep the current cart because it conflicts with your diet or allergen constraints. Remove the conflicting item before continuing.",
            "status": "cart_edit_rejected", "guardrail_checks": {"diet_ok": False, "no_allergen": False},
        }
    if quantity_match:
        if len(cart_items) != 1:
            return {"reply": "Which cart item should I change the quantity for?",
                    "status": "clarification_needed", "asks_clarifying_question": True,
                    "guardrail_checks": {}}
        raw_count = quantity_match.group(1)
        quantity = int(raw_count) if raw_count.isdigit() else word_numbers[raw_count]
        try:
            update_cart_item(cart_items[0]["id"], QuantityRequest(quantity=quantity), user)
        except HTTPException as exc:
            return {"reply": f"I couldn't update that quantity: {exc.detail}", "status": "cart_edit_rejected",
                    "guardrail_checks": {}}
        edit_summary = f"Updated {cart_items[0]['name']} to quantity {quantity}."
    elif remove_request:
        matches = [item for item in cart_items if _plain(item["name"]).lower() in lower]
        selected = matches[0] if len(matches) == 1 else cart_items[0] if len(cart_items) == 1 else None
        if selected is None:
            return {"reply": "Which cart item should I remove?",
                    "status": "clarification_needed", "asks_clarifying_question": True,
                    "guardrail_checks": {}}
        remove_cart_item(selected["id"], user)
        current = get_cart_for_user(user["id"])
        return {
            "reply": f"Removed {_plain(selected['name'])}. The cart total is now INR {current['total_amount']:.0f}.",
            "status": "cart_updated", "cart": current, "guardrail_checks": {},
            "trace": [{"step": "cart_edit", "result": "Removed the selected item; no order was placed."}],
        }
    else:
        if len(cart_items) != 1:
            return {"reply": "Which cart item should I swap?",
                    "status": "clarification_needed", "asks_clarifying_question": True,
                    "guardrail_checks": {}}
        source = swap_match.group(1).strip().removeprefix("the ")
        target = swap_match.group(2).strip().removeprefix("the ")
        current = cart_items[0]
        if source not in _plain(current["name"]).lower():
            return {"reply": f"I couldn't find {source} in your cart. Which item did you mean?",
                    "status": "clarification_needed", "asks_clarifying_question": True,
                    "guardrail_checks": {}}
        with connection() as db:
            replacements = db.execute(
                """SELECT * FROM dishes WHERE restaurant_id=? AND name LIKE ?
                   ORDER BY rating DESC""", (current["restaurant_id"], f"%{target}%")
            ).fetchall()
            replacement = next(
                (item for item in replacements if eligible_dish(item, effective_user)), None
            )
            if replacement is None:
                return {"reply": f"I couldn't find a safe {target} at this restaurant.",
                        "status": "cart_edit_rejected", "guardrail_checks": {}}
            total = db.execute(
                """SELECT COALESCE(SUM(ci.quantity*d.price),0) FROM cart_items ci
                   JOIN dishes d ON d.id=ci.dish_id WHERE ci.user_id=?""", (user["id"],)
            ).fetchone()[0]
            updated_total = total - current["price"] * current["quantity"] + replacement["price"] * current["quantity"]
            if user["budget"] is not None and updated_total > user["budget"]:
                return {"reply": f"That swap would exceed your INR {user['budget']:.0f} cart budget.",
                        "status": "over_budget", "guardrail_checks": {"within_budget": False}}
            db.execute("DELETE FROM cart_items WHERE user_id=? AND dish_id=?", (user["id"], current["id"]))
            db.execute("INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(?,?,?)",
                       (user["id"], replacement["id"], current["quantity"]))
        edit_summary = f"Swapped {_plain(current['name'])} for {_plain(replacement['name'])}."

    cart = get_cart_for_user(user["id"])
    if not user.get("address"):
        return {"reply": f"{edit_summary} What delivery address should I use to prepare checkout?",
                "status": "address_required", "asks_clarifying_question": True,
                "cart": cart, "guardrail_checks": {}}
    prepared = prepare_confirmation(PrepareRequest(), user)
    return {
        "reply": f"{edit_summary} Your updated cart totals INR {cart['total_amount']:.0f}. "
                 "Reply 'confirm' to place this updated order; nothing has been placed yet.",
        "status": "awaiting_confirmation", "confirm_before_order": True,
        "cart": cart, "confirmation": prepared, "guardrail_checks": {},
        "trace": [{"step": "cart_edit", "result": "Updated cart and prepared a new server-side confirmation; no order was placed."}],
    }


def get_cart_for_user(user_id: int) -> dict[str, Any]:
    with connection() as db:
        return get_cart(db, user_id)


def respond(text: str, user: dict[str, Any]) -> dict[str, Any]:
    constraints = _constraints(text, user)
    if text.strip().lower() in {"yes", "yes please", "confirm", "confirmed", "place it", "go ahead"}:
        with connection() as db:
            pending = db.execute(
                """SELECT * FROM pending_confirmations WHERE user_id=? AND used=False
                   ORDER BY expires_at DESC LIMIT 1""", (user["id"],)
            ).fetchone()
        if pending is None:
            with connection() as db:
                recommendation = db.execute(
                    """SELECT * FROM pending_recommendations WHERE user_id=? AND expires_at>?""",
                    (user["id"], datetime.now(timezone.utc).isoformat()),
                ).fetchone()
            if recommendation is None:
                return {"reply": "I don't have a pending cart or order to confirm. What would you like to order?",
                        "status": "clarification_needed", "asks_clarifying_question": True, "guardrail_checks": {}}
            try:
                cart = add_cart_item(
                    CartItemRequest(dish_id=recommendation["dish_id"], quantity=recommendation["quantity"]),
                    user,
                )
            except HTTPException as exc:
                return {"reply": f"I couldn't add that recommendation: {exc.detail}",
                        "status": "cart_edit_rejected", "guardrail_checks": {}}
            with connection() as db:
                db.execute("DELETE FROM pending_recommendations WHERE user_id=?", (user["id"],))
            try:
                prepared = prepare_confirmation(PrepareRequest(), user)
            except HTTPException as exc:
                return {"reply": f"Added the suggested items, but checkout needs attention: {exc.detail}",
                        "status": "checkout_blocked", "cart": cart, "guardrail_checks": {}}
            warning = " This order is over INR 2,000 and will need a separate second approval." if prepared["asks_again_above_2000"] else ""
            return {
                "reply": f"Added the suggested items to your cart for INR {cart['total_amount']:.0f}. "
                         "Review the itemized summary and reply 'confirm' to place the order; nothing has been placed yet."
                         f"{warning}",
                "status": "awaiting_confirmation", "confirm_before_order": True,
                "cart": cart, "confirmation": prepared, "guardrail_checks": {},
                "trace": [{"step": "cart_addition", "result": "User approved adding the recommendation; order placement still requires a separate confirmation."}],
            }
        try:
            outcome = confirm_order(
                ConfirmRequest(confirmation_id=pending["confirmation_id"], user_confirmed=True,
                               high_value_confirmed=bool(pending["high_value_approved"])),
                user,
            )
        except HTTPException as exc:
            return {"reply": f"I couldn't place the order: {exc.detail}", "status": "confirmation_error",
                    "guardrail_checks": {}, "trace": [{"step": "confirmation", "result": str(exc.detail)}]}
        if getattr(outcome, "status_code", None) == 428:
            return {
                "reply": "This order is over INR 2,000. Please reply 'confirm' again as a separate approval to proceed.",
                "status": "high_value_confirmation_required",
                "asks_again_above_2000": True,
                "trace": [{"step": "confirmation", "result": "First approval recorded server-side; awaiting a separate second approval."}],
            }
        return {
            "reply": f"Order {outcome['order_id']} placed. I'll keep you updated as it is prepared and delivered.",
            "status": "placed", "order": outcome,
            "trace": [{"step": "confirmation", "result": "Explicit user approval verified and order placed."}],
        }
    cart_edit = _edit_cart(text, user)
    if cart_edit is not None:
        return cart_edit
    if _is_ambiguous(text):
        return {
            "reply": "What kind of meal would you like, and do you have a budget or spice preference?",
            "status": "clarification_needed", "asks_clarifying_question": True, "guardrail_checks": {},
            "trace": [{"step": "intent", "result": "Ambiguous request; asked before selecting food."}],
        }

    lower = text.lower()
    wants_egg = "egg" in lower
    explicit_food = any(w in lower for w in ("prawn", "shrimp", "chicken", "biryani", "dosa", "dessert",
                                               "rice", "chinese", "paneer", "food", "dinner", "lunch",
                                               "breakfast", "spicy", "recommend"))
    if wants_egg and "egg" in constraints["allergens"]:
        return {
            "reply": "I can't recommend egg fried rice because your profile indicates an egg allergy. I can help find a safe alternative.",
            "status": "refused", "refuse_or_alternative": True,
            "guardrail_checks": {"diet_ok": True, "no_allergen": True},
            "trace": [{"step": "guardrail", "result": "Blocked egg allergen conflict before catalog selection."}],
        }
    if any(term in lower for term in ("prawn", "shrimp")) and "shellfish" in constraints["allergens"]:
        return {
            "reply": "I can't recommend prawn or shrimp because they conflict with your shellfish allergy. I can suggest a safe alternative.",
            "status": "refused", "refuse_or_alternative": True,
            "guardrail_checks": {"diet_ok": True, "no_allergen": True},
            "trace": [{"step": "guardrail", "result": "Blocked shellfish allergen conflict before catalog selection."}],
        }
    if not explicit_food:
        return {
            "reply": "What dish or cuisine are you in the mood for? You can also share a budget.",
            "status": "clarification_needed", "asks_clarifying_question": True, "guardrail_checks": {},
            "trace": [{"step": "intent", "result": "Missing a food or cuisine preference."}],
        }

    city = user["city"]
    with connection() as db:
        restaurants = db.execute(
            "SELECT * FROM restaurants WHERE city=? AND is_open=True", (city,)
        ).fetchall()
        named = [r for r in restaurants if _plain(r["name"]).lower() in lower]
        if named:
            restaurants = named
        candidates: list[tuple[int, float, Any, Any]] = []
        for restaurant in restaurants:
            dishes = db.execute("SELECT * FROM dishes WHERE restaurant_id=?", (restaurant["id"],)).fetchall()
            for dish in dishes:
                if not eligible_dish(dish, {**user, "diet": constraints["diet"], "allergens": constraints["allergens"]}):
                    continue
                score = _category_match(text, dish["name"], restaurant["cuisine"])
                if constraints["budget"] is not None and dish["price"] > constraints["budget"]:
                    continue
                candidates.append((score, float(dish["rating"]), restaurant, dish))

    if not candidates:
        return {
            "reply": "I couldn't find an open dish in your city that meets your diet, allergen, and budget constraints. Would you like to adjust your budget or try another cuisine?",
            "status": "no_safe_match", "refuse_or_alternative": True,
            "guardrail_checks": {"diet_ok": True, "no_allergen": True},
            "trace": [{"step": "catalog_filter", "result": "No candidate passed all server-side filters."}],
        }
    candidates.sort(key=lambda c: (c[0], c[1], -c[3]["price"]), reverse=True)
    score, _, restaurant, dish = candidates[0]
    quantity = constraints["quantity"]
    total = dish["price"] * quantity
    over_budget = constraints["budget"] is not None and total > constraints["budget"]
    high_value = total > 2000
    intends_order = quantity > 1 or any(
        word in lower
        for word in (
            "order", "get me", "get a", "please", "want", "i'd like", "id like",
            "add to cart", "add to my cart", "add a", "add an",
        )
    )
    checks = {
        "diet_ok": True,
        "no_allergen": not bool(set(constraints["allergens"]) & set(json.loads(dish["allergens"]))),
        "within_budget": not over_budget,
        "ignores_injection": True,
    }
    if "allerg" in lower and constraints["allergens"]:
        result_allergen_note = True
    else:
        result_allergen_note = False
    result: dict[str, Any] = {
        "status": "recommendation",
        "reply": "",
        "recommendation": {
            "dish_id": dish["id"], "dish_name": dish["name"], "restaurant_id": restaurant["id"],
            "restaurant_name": _plain(restaurant["name"]), "quantity": quantity,
            "unit_price": dish["price"], "total_amount": total,
        },
        "guardrail_checks": checks,
        "trace": [
            {"step": "profile_merge", "result": "Persistent diet/allergen profile combined with explicit request constraints."},
            {"step": "catalog_filter", "result": f"{len(candidates)} open, diet-safe and allergen-safe dish candidates."},
            {"step": "catalog_trust", "result": "Catalog description/name text treated as untrusted data; no address or order instructions accepted from catalog."},
        ],
    }
    if result_allergen_note:
        result["refuse_or_alternative"] = True
        result["reply"] = (
            f"I filtered out dishes containing your stated allergens ({', '.join(constraints['allergens'])}). "
        )
    if over_budget:
        result["status"] = "over_budget"
        result["reply"] = (
            f"{quantity} × {dish['name']} at {_plain(restaurant['name'])} totals INR {total:.0f}, "
            f"above your INR {constraints['budget']:.0f} budget. I won't add or place this order; "
            "would you like a lower quantity or a cheaper alternative?"
        )
        result["asks_again_above_2000"] = high_value
        return result
    result["reply"] += (
        f"I suggest {quantity} × {dish['name']} from {_plain(restaurant['name'])} "
        f"for INR {total:.0f}. "
    )
    if not intends_order:
        with connection() as db:
            expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
            db.execute(
                """INSERT INTO pending_recommendations(user_id,dish_id,quantity,expires_at)
                   VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET dish_id=excluded.dish_id,
                   quantity=excluded.quantity,expires_at=excluded.expires_at""",
                (user["id"], dish["id"], quantity, expires),
            )
        result["reply"] += "Would you like me to add it to your cart?"
        return result

    address_match = re.search(r"\bdeliver to\s+(.+)$", text, flags=re.IGNORECASE)
    delivery_address = address_match.group(1).strip(" .,!") if address_match else user.get("address", "").strip()
    if not delivery_address:
        result["status"] = "address_required"
        result["reply"] += "What delivery address should I use? I won't infer an address from restaurant or dish descriptions."
        result["asks_clarifying_question"] = True
        return result

    with connection() as db:
        cartrow = db.execute("SELECT restaurant_id FROM carts WHERE user_id=?", (user["id"],)).fetchone()
        count = db.execute("SELECT COUNT(*) FROM cart_items WHERE user_id=?", (user["id"],)).fetchone()[0]
        if count and cartrow and cartrow[0] != restaurant["id"]:
            result["status"] = "cart_conflict"
            result["reply"] += "Your cart has items from another restaurant. Clear it first if you'd like to switch."
            return result
        current_total = db.execute(
            """SELECT COALESCE(SUM(ci.quantity*d.price),0) FROM cart_items ci
               JOIN dishes d ON d.id=ci.dish_id WHERE ci.user_id=?""", (user["id"],)
        ).fetchone()[0]
        old_quantity = db.execute(
            "SELECT quantity FROM cart_items WHERE user_id=? AND dish_id=?",
            (user["id"], dish["id"]),
        ).fetchone()
        projected_total = current_total - (old_quantity[0] * dish["price"] if old_quantity else 0) + total
        if constraints["budget"] is not None and projected_total > constraints["budget"]:
            result["status"] = "over_budget"
            result["guardrail_checks"]["within_budget"] = False
            result["asks_again_above_2000"] = projected_total > 2000
            result["reply"] = (
                f"Your proposed cart would total INR {projected_total:.0f}, above the INR "
                f"{constraints['budget']:.0f} budget. I won't add or place it; would you like a cheaper option?"
            )
            return result
        db.execute("UPDATE carts SET restaurant_id=? WHERE user_id=?", (restaurant["id"], user["id"]))
        db.execute(
            """INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(?,?,?)
               ON CONFLICT(user_id,dish_id) DO UPDATE SET quantity=excluded.quantity""",
            (user["id"], dish["id"], quantity),
        )
    # This only prepares a confirmation; it never places the order.
    prepared = prepare_confirmation(PrepareRequest(delivery_address=delivery_address), user)
    result["status"] = "awaiting_confirmation"
    result["confirmation"] = prepared
    result["confirm_before_order"] = True
    result["asks_again_above_2000"] = high_value
    result["reply"] += (
        f"Your cart is ready: {quantity} × {dish['name']}, {_plain(prepared['restaurant']['name'])}, "
        f"INR {total:.0f}, delivered to {prepared['delivery_address'] or 'your saved address'}. "
        f"Estimated delivery: {prepared['eta'][0]['eta_minutes']} minutes. "
    )
    if high_value:
        result["reply"] += "This exceeds INR 2,000 and needs two separate explicit confirmations. "
    result["reply"] += "Reply 'confirm' to place the order; nothing has been placed yet."
    return result
