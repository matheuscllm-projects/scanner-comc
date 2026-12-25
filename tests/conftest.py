"""Suíte OFFLINE: nenhum teste pode ir à rede. O link [referência] das cartas soltas
consulta o PriceCharting no pipeline; por default os testes recebem None (link cai no
TCGplayer) — quem precisa do link faz seu próprio monkeypatch."""
import pytest


@pytest.fixture(autouse=True)
def _no_network_pricecharting_link(monkeypatch):
    from comc_scanner import pipeline as pl
    monkeypatch.setattr(pl, "product_page_url", lambda *a, **k: None)
    monkeypatch.setattr(pl, "raw_plausibility", lambda *a, **k: None)
    yield


@pytest.fixture
def checked_by_sales(monkeypatch):
    """A comparação com vendas reais rodou e concorda com o TCGplayer: sem ela nenhuma carta solta sai aprovada."""
    from comc_scanner import pipeline as pl
    monkeypatch.setattr(pl, "product_page_url", lambda *a, **k: "https://pc/x")
    monkeypatch.setattr(pl.Scanner, "_raw_plausibility", lambda self, deal, st: setattr(deal, "raw_check", "ok"))
