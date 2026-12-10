
def test_parse_symbols_giu_thu_tu_va_loai_trung():
    assert data.parse_symbols("hpg, VCB; hpg\nree") == ["HPG", "VCB", "REE"]


def test_watchlist_frame_giu_thu_tu_nguoi_dung():
    stocks = pd.DataFrame({"symbol": ["AAA", "BBB", "CCC"], "value": [1, 2, 3]})
    assert data.watchlist_frame(stocks, ["CCC", "AAA"]).symbol.tolist() == ["CCC", "AAA"]


def test_filter_stocks_loc_ten_va_cong_ty():
    stocks = _stocks()
    stocks["company_name"] = ["Alpha", "Beta", "Beta Holdings", "Gamma"]
    stocks["exchange"] = ["HOSE", "HOSE", "HNX", "HOSE"]
    stocks["risk_gate"] = ["qua", "doc_tin_truoc", "qua", "cho_bctc_ke_tiep"]
    stocks["valuation_band_current"] = ["rẻ", "đắt", "rẻ", "hợp lý"]
    assert data.filter_stocks(
        stocks, liquid_only=False, search="hold", exchange="HNX"
    ).symbol.tolist() == ["BBB"]
    assert data.filter_stocks(
        stocks, liquid_only=False, risk_gate="qua", valuation_band="rẻ"
    ).symbol.tolist() == ["AAA", "BBB"]
