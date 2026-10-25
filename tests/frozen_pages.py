"""Frozen page states and decision shapes from recorded runs, shared by tests.

Not a test module. These strings are verbatim from run logs; the tests that pin
thresholds over them must all read the same copy, or a retune of one file silently
stops measuring the run the gate was calibrated on.
"""

# The frozen IANA end state, from the run that motivated the end-state guard (the
# 21:30 release-gate run). Truncated there at ~200 chars, but the tail is a real
# sentence, so it clears the shell gate.
IANA_TEXT = (
    "Domains\nProtocols\nNumbers\nAbout\nInstructions and Guides\nExample Domains\n"
    "A number of domains such as\nexample.com\nand\nexample.org\nare maintained\n"
    "for documentation purposes. These domains may be used as…"
)
IANA_URL = "https://www.iana.org/help/example-domains"
IANA_PAGE = {"url": IANA_URL, "title": "", "text": IANA_TEXT}

# The exact goal that run was given, and the exact control it clicked.
GATE_GOAL = "Go to example.com and click the 'More information...' / 'Learn more' link, then stop."
GATE_CLICK = "More information..."

# The goal and destination from the live S1a row, verbatim.
S1A_GOAL = "Open the Tether currency page on CoinMarketCap; done when the Tether page is showing."
S1A_PAGE = {
    "url": "https://coinmarketcap.com/currencies/tether/",
    "title": "Tether Price (USD) | CoinMarketCap",
    "text": (
        "Tether\nTether Price (USD)\n$0.9998\n1.00\nMarket Cap Rankings\n"
        "Tether is a cryptocurrency whose value is pegged to the United States dollar."
    ),
    "actions": [],
}
S1A_START = "https://coinmarketcap.com/"

# The goal and destination from the M7 false-done row, verbatim. The text is the real
# event page's prose, not the three-label stub the final_view carried: a shell page
# would be turned away by `page_is_shell` and the run would never reach the bypass
# clause this file is about.
M7_GOAL = "Open an event's detail page and scroll to its order book; stop when the bids and asks widget is visible."
M7_PAGE = {
    "url": "https://polymarket.com/event/btc-updown-5m-1791012900",
    "title": "BTC Up or Down 5m Predictions & Odds 2026 | Polymarket",
    "text": (
        "This market resolves to Yes if the price of Bitcoin is higher at the end of the five "
        "minute window. Traders are betting on whether the price will be above or below the "
        "opening value.\nOverview\nOrder Book"
    ),
    "actions": [],
}
M7_START = "https://polymarket.com/"


def clicks(n, label="Learn more"):
    """n executed clicks in this run's own history, the shape agent.py writes."""
    return [
        {"step": i + 1, "kind": "click", "operation": "CLICK", "action": label, "page_changed": True} for i in range(n)
    ]


# The observed page and the two decision shapes a stale retry recovers a label from.
OBSERVED = {"actions": [{"kind": "click", "node": 4, "label": "Learn more", "role": "link"}]}
NO_CRITERIA = {"operation": "CLICK", "target": "1", "request": {"questions": {}}}
WITH_CRITERIA = {
    "operation": "CLICK",
    "target": "1",
    "request": {"questions": {"click_target": {"criteria": {"1": "[1] Learn more; link"}}}},
}
