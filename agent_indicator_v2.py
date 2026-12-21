name: Agent Option Signals

on:
  schedule:
    - cron: "5 3 * * 1-5" # 08:35 IST
    - cron: "10 8 * * 1-5" # 13:40 IST
    - cron: "10 13 * * 1-5" # 18:40 IST
  workflow_dispatch:
    inputs:
      test_mode:
        description: "सिर्फ Telegram test करें"
        type: boolean
        default: true

concurrency:
  group: agent-options
  cancel-in-progress: false

jobs:
  scan:
    runs-on: ubuntu-latest
    timeout-minutes: 355
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Install
        run: pip install --upgrade yfinance pandas requests

      - name: Restore state
        uses: actions/cache/restore@v4
        with:
          path: option_state.json
          key: option-state-${{ github.run_id }}
          restore-keys: option-state-

      - name: Run scanner
        env:
          TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN || secrets.TELEGRAM_TOKEN || secrets.BOT_TOKEN }}
          TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID || secrets.CHAT_ID }}
          UPSTOX_ANALYTICS_TOKEN: ${{ secrets.UPSTOX_ANALYTICS_TOKEN || secrets.UPSTOX_TOKEN || secrets.UPSTOX_ACCESS_TOKEN }}
          TEST_MODE: ${{ github.event_name == 'workflow_dispatch' && inputs.test_mode }}
        run: |
          HOUR=$(TZ=Asia/Kolkata date +%H%M)
          if [ "$HOUR" -lt "1200" ]; then export RUN_UNTIL=13:45
          elif [ "$HOUR" -lt "1700" ]; then export RUN_UNTIL=18:45
          else export RUN_UNTIL=23:58; fi
          python -u option_signals.py

      - name: Save state
        if: always() && hashFiles('option_state.json') != ''
        uses: actions/cache/save@v4
        with:
          path: option_state.json
          key: option-state-${{ github.run_id }}

