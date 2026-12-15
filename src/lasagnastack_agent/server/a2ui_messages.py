"""A2UI v1.0 surfaces the chat embeds between messages.

Today there's one: the editor's `offer_choices` becomes a question with a button per
option. A click comes back as a standard A2UI action (`choose`, with the option in
its context), which the backend turns into the creator's next message.

These are built from the tool call's arguments, not written by the model: the model
only decides *that* it wants a choice and what the options are. A2UI is the contract,
so the frontend renders them with the stock `@a2ui/react` renderer and basic catalog.
"""

from typing import Any

VERSION = "1.0"
CATALOG_ID = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"
CHOOSE_ACTION = "choose"

Message = dict[str, Any]


def choices(surface_id: str, question: str, options: list[str]) -> list[Message]:
    buttons = [f"option_{n}" for n in range(len(options))]
    components: list[dict[str, Any]] = [
        {"id": "root", "component": "Column", "children": ["question", "options"]},
        {"id": "question", "component": "Text", "text": question},
        {"id": "options", "component": "Row", "children": buttons},
    ]
    for button, option in zip(buttons, options, strict=True):
        components += [
            {
                "id": button,
                "component": "Button",
                "child": f"{button}_label",
                "action": {"event": {"name": CHOOSE_ACTION, "context": {"option": option}}},
            },
            {"id": f"{button}_label", "component": "Text", "text": option},
        ]
    return [
        {"version": VERSION, "createSurface": {"surfaceId": surface_id, "catalogId": CATALOG_ID}},
        {
            "version": VERSION,
            "updateComponents": {"surfaceId": surface_id, "components": components},
        },
    ]


def delete(surface_id: str) -> Message:
    return {"version": VERSION, "deleteSurface": {"surfaceId": surface_id}}
