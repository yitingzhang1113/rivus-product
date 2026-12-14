locals {
  rivus_secrets = {
    "rivus/prod/anthropic"   = "Anthropic API key"
    "rivus/prod/robinhood"   = "Robinhood broker credentials"
    "rivus/prod/coinbase"    = "Coinbase broker credentials"
    "rivus/prod/okx"         = "OKX broker credentials"
    "rivus/prod/polymarket"  = "Polymarket prediction market credentials"
    "rivus/prod/kalshi"      = "Kalshi prediction market credentials"
    "rivus/prod/telegram"    = "Telegram bot token"
    "rivus/prod/smtp"        = "SMTP password"
    "rivus/prod/rivus"       = "Rivus admin token"
    "rivus/prod/tiingo"      = "Tiingo market-data API key (TIINGO_KEY)"
    "rivus/prod/alpaca"      = "Alpaca market-data credentials (ALPACA_KEY/ALPACA_SECRET)"
    "rivus/prod/twelve_data" = "Twelve Data market-data API key (TWELVE_DATA_KEY)"
    "rivus/prod/polygon"     = "Polygon market-data API key (POLYGON_KEY)"
    "rivus/prod/sec_xbrl"    = "SEC EDGAR fair-access contact User-Agent (SEC_XBRL_USER_AGENT) — a required request header, not a credential"
    "rivus/prod/databento"   = "Databento historical tick/depth API key (DATABENTO_KEY)"
    # ORATS deliberately NOT here — see rivus/secrets_loader.py's comment and
    # ADR-123's 2026-08-05 addendum. Vendor sign-up is blocked on an
    # unresolved business-model question, not cost; nothing consumes this
    # data today.
  }

  # THE single source every market-data GetSecretValue allowlist in this root
  # derives from (batch.tf, compute_worker.tf, trading_worker.tf, iam.tf). Adding
  # a vendor here lands it on every role at once, instead of half-landing on some.
  # Must stay equal to rivus/secrets_loader.py::_MARKET_DATA_SECRET_TEMPLATES;
  # that equality is enforced by
  # tests/infra/test_market_data_secret_allowlist_parity.py.
  market_data_secret_names = [
    "rivus/prod/tiingo",
    "rivus/prod/alpaca",
    "rivus/prod/twelve_data",
    "rivus/prod/polygon",
    "rivus/prod/sec_xbrl",
    "rivus/prod/databento",
  ]
}

resource "aws_secretsmanager_secret" "rivus" {
  for_each                = local.rivus_secrets
  name                    = each.key
  description             = each.value
  recovery_window_in_days = 7

  tags = merge(var.tags, { Name = each.key })
}
