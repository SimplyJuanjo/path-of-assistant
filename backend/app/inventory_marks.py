"""Session-only backpack hints. The game supplies no stable identity or position in item text."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.item_parser import parse_single_item
from app.item_text_table import load_table


@dataclass(frozen=True)
class Advice:
    code: str
    reason: str
    market_label: str = ""
    decisive: bool = False


def combine(advice: Advice, price: dict) -> Advice:
    code = advice.code
    if price.get("valuable") and code not in ("G", "C"):
        code = "P"
    elif not advice.decisive and "valuable" not in price and code in ("V", "R", "D"):
        code = "?"
    return Advice(code, advice.reason, price.get("label") or "sin precio")


# RGB, letter and caption. These are suggestions, never actions or live prices.
STYLES = {
    "G": (0x4DE596, "Guardar"),
    "C": (0xFF883D, "Craftear"),
    "P": (0xCE96FF, "Comercio"),
    "D": (0xFFCE49, "Desencantar"),
    "R": (0x57BCFF, "Reciclar"),
    "V": (0xFF7068, "Vender al PNJ"),
    "…": (0x71EDFF, "Calculando"),
    "M": (0xB8C2FF, "Mantén el actual"),
    "?": (0xFFB5CE, "Revisar"),
}

GEAR = set("""
Amulets|Belts|Body Armours|Boots|Bows|Bucklers|Crest Shields|Crossbows|Daggers|Foci|Gloves|Helmets|
One Hand Maces|One Hand Swords|Quarterstaves|Quivers|Rings|Sceptres|Spears|Staves|Talismans|Targes|
Tower Shields|Traps|Two Hand Maces|Two Hand Swords|Wands|Shields
""".strip().replace("\n", "").split("|"))


def recommend(text: str) -> Advice:
    """Conservative campaign priorities for a minion Witch, using only copied, visible stats."""
    if re.search(r"(?im)^(sin identificar|no identificado|unidentified)\s*$", text):
        return Advice("?", "Identifica el objeto primero")
    unknown = []
    if "Rareza:" in text or "Clase de objeto:" in text:
        table = load_table("spanish")
        if not table:
            return Advice("?", "Sin traducción local")
        text, unknown = table.translate(text)
    item = parse_single_item(text)
    rarity = item.get("rarity")
    slot = item.get("item_class")
    props = item.get("properties", {})
    if props.get("unidentified"):
        return Advice("?", "Identifica el objeto primero")
    if rarity == "Unique":
        return Advice("P", "Único · comprueba su valor")
    if rarity in ("Gem", "Currency", "Quest", "Quest Item") or slot in ("Currency", "Jewels", "Waystones", "Augment"):
        return Advice("G", "Recurso, gema o joya")
    if not slot or slot not in GEAR or rarity not in ("Rare", "Magic", "Normal"):
        return Advice("?", "Comprueba el tipo de objeto")
    stats = item.get("highlights", {})
    res = item.get("resistances", {})
    life = stats.get("max_life", 0)
    total = res.get("total_elemental_res", 0) + res.get("chaos", 0)
    mods = "\n".join(item.get("mods", []))
    if re.search(r"\+\d+ to Level of (?:all )?Minion Skills", mods, re.I):
        return Advice("G", "Niveles de esbirros")
    if stats.get("spirit", 0) >= 20 or (slot == "Sceptres" and (
        item.get("defences", {}).get("spirit", 0) >= 120 or "increased Spirit" in mods
    )):
        return Advice("G", "Espíritu para reservas")
    if slot == "Boots" and stats.get("movement_speed", 0) >= 20:
        return Advice("G", "Velocidad de movimiento")
    if total >= 55 or (life >= 50 and total >= 20) or (slot == "Rings" and res.get("cold", 0) >= 30):
        return Advice("G", "Resistencias o vida y resistencias")
    if re.search(r"\+[3-9]\d* to Level of .*Skills|[Ff]ractured", mods):
        return Advice("P", "Modificador especial · verifica el precio")
    if props.get("corrupted") or props.get("mirrored") or item.get("rune_mods"):
        return Advice("?", "Objeto modificado o con runas")
    if slot == "Sceptres" or item.get("base_type") == "Lunar Amulet":
        return Advice("?", "Posible base para esbirros")
    if any(not line.startswith("(no known base type") for line in unknown):
        return Advice("?", "Hay propiedades sin traducir")
    if slot in ("Rings", "Amulets", "Belts") or (item.get("item_level") or 0) >= 65:
        return Advice("?", "Joyería o base de nivel alto")
    if life >= 70 or total >= 35 or "Minion" in mods or "Spirit" in mods:
        return Advice("?", "Comprueba los atributos útiles")
    if item.get("sockets") or item.get("quality", 0) > 0:
        return Advice("R", "Tiene huecos o calidad")
    if rarity == "Normal":
        return Advice("V", "Base normal sin huecos ni calidad")
    if not mods or not item.get("item_level"):
        return Advice("?", "Faltan datos para decidir")
    return Advice("D", "Sin prioridades detectadas · confirma antes")


@dataclass(frozen=True)
class Grid:
    """12 columns. Backpack and standard stash use different origins and row counts."""
    x: int
    y: int
    width: int
    height: int
    rows: int = 5

    @classmethod
    def from_client(cls, left: int, top: int, width: int, height: int) -> Grid:
        scale = height / 1440
        return cls(left + width - round(865 * scale), top + round(787 * scale),
                   round(842 * scale), round(351 * scale))

    def cell(self, x: int, y: int) -> tuple[int, int] | None:
        x, y = x - self.x, y - self.y
        if 0 <= x < self.width and 0 <= y < self.height:
            return x * 12 // self.width, y * self.rows // self.height
        return None

    def rect(self, cell: tuple[int, int]) -> tuple[int, int, int, int]:
        col, row = cell
        # Match the first integer pixel that belongs to each cell in cell().
        return ((col * self.width + 11) // 12, (row * self.height + self.rows-1) // self.rows,
                ((col + 1) * self.width + 11) // 12, ((row + 1) * self.height + self.rows-1) // self.rows)


@dataclass
class Marks:
    cells: dict[tuple[int, int], Advice] = field(default_factory=dict)
    shown: bool = False
    hover: tuple[int, int] | None = None
    border_seen: bool = False
    misses: int = 0
    suppressed: bool = False
    empty_once: set[tuple[int, int]] = field(default_factory=set)
    tab: int = 0

    def observe_empty(self, empty: set[tuple[int, int]]) -> set[tuple[int, int]]:
        """Only remove after two consecutive observations of an empty slot."""
        confirmed = self.empty_once & empty & self.cells.keys()
        self.empty_once = empty.intersection(self.cells)
        for cell in confirmed:
            self.command("remove", cell)
        return confirmed

    def observe_panel(self, visible: bool | None) -> bool:
        """A shop can reopen the same backpack without an I key event."""
        if visible is None or not self.cells:
            return False
        old = self.shown
        if visible:
            self.misses = 0
            self.border_seen = True
            if not self.suppressed:
                self.shown = True
        else:
            self.misses += 1
            if self.misses >= 3:
                if self.border_seen:
                    self.shown = False
                self.border_seen = self.suppressed = False
        return old != self.shown

    def resolve(self, cell, expected: Advice, result: Advice) -> bool:
        # Identity, not equality: a later Ctrl+C can have identical pending text.
        if self.cells.get(cell) is not expected:
            return False
        self.cells[cell] = result
        return True

    def put(self, cell: tuple[int, int], advice: Advice) -> None:
        self.empty_once.discard(cell)
        self.cells.pop(cell, None)
        self.cells[cell] = advice
        self.suppressed = False
        self.shown = True

    def command(self, action: str, cell: tuple[int, int] | None = None) -> None:
        if action == "clear":
            self.cells.clear()
            self.hover = None
        elif action == "remove" and cell is not None:
            self.cells.pop(cell, None)
            self.empty_once.discard(cell)
            if self.hover == cell:
                self.hover = None
        elif action in ("toggle", "inventory"):
            self.shown = not self.shown
            self.suppressed = action == "toggle" and not self.shown
        elif action == "hide":
            self.shown = False
        if not self.shown or not self.cells:
            self.empty_once.clear()
        if not self.cells:
            self.shown = False
            self.border_seen = self.suppressed = False
            self.misses = 0


class CopyGate:
    """Pair a manual Ctrl+C with one clipboard update, keeping the cursor at key-down."""
    def __init__(self, seq: int):
        self.seq = seq
        self.held = False
        self.pending: tuple[int, int] | None = None
        self.until = 0.0
        self.retry_at: float | None = None

    def retry(self, point, now: float) -> None:
        # Windows can announce EmptyClipboard before the game's Unicode data is ready.
        if now < self.until:
            self.pending = point
            self.retry_at = now + 0.03

    def poll(self, seq: int, pressed: bool, now: float, cursor, *, owned=None) -> tuple[int, int] | None:
        changed, self.seq = seq != self.seq, seq
        if now > self.until:
            self.pending = self.retry_at = None
        if pressed and not self.held:
            self.pending = cursor()
            self.until = now + 0.4
            self.retry_at = None
        self.held = pressed
        if changed and self.pending is None and owned and owned():
            self.pending = cursor()
            self.until = now + 0.4
        if self.pending is not None and (changed or (self.retry_at is not None and now >= self.retry_at)):
            self.retry_at = None
            point, self.pending = self.pending, None
            return point
        return None
