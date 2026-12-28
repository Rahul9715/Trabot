import threading, time
from datetime import datetime, timezone
from .state import state
from .config import UPSTOX_ANALYTICS_TOKEN

def check_certificates(feeder_module):
    """The SDK turns off certificate checks for the price stream. That would let anyone on the network path
    read the token or send false prices, so put the checks back."""
    import websocket
    from types import SimpleNamespace

    class Verified(websocket.WebSocketApp):
        def run_forever(self, *args, **kwargs):
            kwargs["sslopt"] = {}   # the library's default: trusted certificate and matching host name
            return super().run_forever(*args, **kwargs)
    feeder_module.websocket = SimpleNamespace(WebSocketApp=Verified, ABNF=websocket.ABNF)


class UpstoxFeed:
    """Uses official Upstox Python SDK MarketDataStreamerV3.
    Requires UPSTOX_ANALYTICS_TOKEN (or UPSTOX_ACCESS_TOKEN) and the SDK. Stream decoding is handled by SDK.
    """
    def __init__(self):
        self.streamer = None
        self.thread = None
        self.keys: list[str] = []
        self.lock = threading.Lock()

    def start(self, instrument_keys: list[str]):
        if not UPSTOX_ANALYTICS_TOKEN:
            raise RuntimeError("Set UPSTOX_ANALYTICS_TOKEN before starting live feed.")
        with self.lock:   # the dashboard button and the keeper can both ask
            self._start(instrument_keys)

    def _start(self, instrument_keys: list[str]):
        self.keys = list(instrument_keys)
        self.stop()   # one stream at a time; reconnecting must not leave the old one running
        import upstox_client
        from upstox_client.feeder import market_data_feeder_v3
        check_certificates(market_data_feeder_v3)
        cfg = upstox_client.Configuration()
        cfg.access_token = UPSTOX_ANALYTICS_TOKEN
        api_client = upstox_client.ApiClient(cfg)
        streamer = self.streamer = upstox_client.MarketDataStreamerV3(api_client, instrument_keys, "full")

        def on_open(*args):
            if self.streamer is streamer:
                state.connected = True
        def on_close(*args):
            if self.streamer is streamer:   # ignore a replaced stream closing late
                state.connected = False
        def on_error(*args):
            if self.streamer is streamer:
                state.connected = False
        def on_message(message):
            now = datetime.now(timezone.utc).isoformat()
            feeds = message.get("feeds", {}) if isinstance(message, dict) else {}
            for instrument_key, item in feeds.items():
                ltpc = item.get("ltpc") or item.get("fullFeed", {}).get("marketFF", {}).get("ltpc") or item.get("fullFeed", {}).get("indexFF", {}).get("ltpc") or {}
                ltp = ltpc.get("ltp")
                if ltp is not None:
                    state.tick(instrument_key, {"ltp": float(ltp), "instrument_key": instrument_key,
                                                "received_at": now, "raw": item})
        self.streamer.on("open", on_open)
        self.streamer.on("close", on_close)
        self.streamer.on("error", on_error)
        self.streamer.on("message", on_message)
        self.streamer.auto_reconnect(False)   # keeper.py reconnects; two retry loops could leave two streams
        self.thread = threading.Thread(target=self.streamer.connect, daemon=True)
        self.thread.start()

    def stop(self):
        old, self.streamer = self.streamer, None
        try:
            if old:
                old.disconnect()
        except Exception:
            pass   # it never opened, or is already closed
        state.connected = False

feed = UpstoxFeed()
