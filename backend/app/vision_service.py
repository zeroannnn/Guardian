# vision_service.py
# 後端通知pi去視覺辨識，模擬通知樹莓派開始掃描
# 這裡會是 MQTT 發佈訊息或 Webhook

from datetime import datetime
from app.config import get_settings

import json
import logging
import boto3  # AWS SDK



logger = logging.getLogger("guardianrack.notifications.vision_service")
settings = get_settings()


def notify_pi_to_start_scan(node_id: str | None, session_id: str):  
    
    topic = f"nodes/{node_id}/command" ## node_id -> AWS IoT Core "Thing Name"
    payload = {
        "action": "start_scan",
        "session_id": session_id,
        "timestamp": datetime.now().isoformat()
    }

    if settings.use_aws:
        try:
            client = boto3.client('iot-data', region_name=settings.aws_region)
            response = client.publish(
                topic=topic,
                qos=1,
                payload=json.dumps(payload)
            )
            logger.info(f"AWS IoT Published to {topic}: {response}")
            return True
        except Exception as e:
            logger.error(f"AWS IoT Publish Error: {e}")
            return False
    else:
        print(f"DEBUG: [Mock MQTT] Topic: {topic} | Payload: {payload}")
        return True
