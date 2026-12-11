"""Isolated Gateway child used by live workflow acceptance."""
import argparse
from pathlib import Path

import uvicorn
from gateway.app import create_app
from gateway.config import GatewaySettings

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    app = create_app(GatewaySettings(data_dir=args.data, gateway_id="workflow-acceptance-gateway",
        public_origin=f"http://127.0.0.1:{args.port}", stun_port=0, stun_urls=[],
        web_dist=Path(__file__).resolve().parents[2] / "gateway-web" / "dist",
        workspace_web_dist=Path(__file__).resolve().parents[2] / "web" / "dist"))
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
