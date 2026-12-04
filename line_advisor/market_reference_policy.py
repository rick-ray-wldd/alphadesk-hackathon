# Internal multiple history is a research worksheet, so customer-facing review
# rejects its labels as well as price conclusions and targets.
MARKET_REFERENCE_TERMS = (
    r"估[值値價价]|目[標标][價价]|(?:隱含|隐含|推算|合理|公允|情境|加權|加权)(?:的)?股[價价]|"
    r"(?:合理|公允)[價价]|本益比|市盈率|股[價价][營营]收比|市[銷销]率|同[業业](?:市場數據比較|參考(?:值|表)?)|"
    r"高估|低估|便宜|值得|"
    r"\b(?:price\s+target|target\s+(?:share\s+)?price|implied\s+(?:(?:share|equity)\s+)?price|"
    r"fair\s+value|valuation|P\s*/\s*[ES]|price[ -]+to[ -]+(?:earnings|sales))\b"
)
