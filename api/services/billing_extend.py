import hashlib
import json
import logging
import threading
import time
import uuid
from datetime import datetime

import requests
from flask import Response, request

from configs import dify_config
from extensions.ext_database import db
from models.account import Account
from models.account_money_extend import AccountLayoverRecordExtend, AccountMoneyExtend
from models.ai_draw_extnd import ForwardingAddressExtend

# Create a shared dictionary
billing = {}
# Create a lock object
dict_lock = threading.Lock()


def thread_billing_write(key: str, billing_info: ForwardingAddressExtend):
    global billing
    with dict_lock:
        billing[key] = [
            json.dumps(
                {
                    "id": billing_info.id,
                    "path": billing_info.path,
                    "models": billing_info.models,
                    "status": billing_info.status,
                    "billing": billing_info.billing,
                    "description": billing_info.description,
                    "content_type": billing_info.content_type,
                    "forwarding_id": billing_info.forwarding_id,
                }
            ),
            int(time.time()),
        ]


def thread_billing_read(forwarding_id: str, path: str) -> ForwardingAddressExtend | None:
    global billing
    url_path = "/".join(path.split("/")[1:])
    key = f"{forwarding_id}_{url_path}"
    info = billing.get(key)
    if info is not None and info[1] < int(time.time()) + 600:
        if info[0] is not None:
            address_dict_back = json.loads(info[0])
            return ForwardingAddressExtend(
                id=address_dict_back["id"],
                path=address_dict_back["path"],
                models=address_dict_back["models"],
                status=address_dict_back["status"],
                billing=address_dict_back["billing"],
                description=address_dict_back["description"],
                content_type=address_dict_back["content_type"],
                forwarding_id=address_dict_back["forwarding_id"],
            )
    billing_info: ForwardingAddressExtend = (
        db.session.query(ForwardingAddressExtend)
        .filter(ForwardingAddressExtend.forwarding_id == forwarding_id, ForwardingAddressExtend.path == url_path)
        .first()
    )
    if billing_info is not None:
        thread_billing_write(key, billing_info)
    else:
        billing[key] = [None, int(time.time())]
    return billing_info


class AiDrawBilling:
    @classmethod
    def calculate_user_billing_information(cls, account_id: str, forwarding: str, path: str, data: dict) -> (int, str):
        """
        Handling fee processing for forward transmission
        :param account_id: string
        :param forwarding: string
        :param path: string
        :param data: dict
        """
        account: Account = db.session.query(Account).filter(Account.id == account_id).first()
        if account is None:
            return 0, "user does not exist"
        info: ForwardingAddressExtend = thread_billing_read(forwarding, path)
        if info is None:
            return 0, "count not found"
        # differentiate request types
        funds, money = info.funds_settlement(data, info.decode_billing)
        # 计费
        account_money = db.session.query(AccountMoneyExtend).filter(AccountMoneyExtend.account_id == account.id).first()
        if account_money:
            if float(account_money.used_quota) + money > float(account_money.total_quota):
                return 500, "Insufficient balance"
            db.session.query(AccountMoneyExtend).filter(AccountMoneyExtend.account_id == account.id).update(
                {"used_quota": float(account_money.used_quota) + money}
            )
        else:
            account_money_add = AccountMoneyExtend(
                account_id=account.id,
                used_quota=money,
                total_quota=15,  # TODO 初始总额度这里到时候默认15要改
            )
            db.session.add(account_money_add)
        # 储存记录
        db.session.add(
            AccountLayoverRecordExtend(
                account_id=account_id, forwarding_id=forwarding, money=money, info=funds, created_at=datetime.now()
            )
        )
        db.session.commit()

        return money, ""

    @classmethod
    def ocr_translate(cls, image_base64, to_lang_code, from_code):
        # 获取凭据
        if not dify_config.YOUDAO_APP_KEY or not dify_config.YOUDAO_APP_SECRET:
            return "", "请在配置文件中设置有道翻译的APP_KEY和APP_SECRET"

        # 准备API请求参数
        salt = str(uuid.uuid4())
        curtime = str(int(time.time()))

        # 计算input
        if len(image_base64) <= 20:
            input_str = image_base64
        else:
            input_str = image_base64[:10] + str(len(image_base64)) + image_base64[-10:]

        # 计算签名
        sign_str = dify_config.YOUDAO_APP_KEY + input_str + salt + curtime + dify_config.YOUDAO_APP_SECRET
        sign = hashlib.sha256(sign_str.encode("utf-8")).hexdigest()

        # 发送请求
        try:
            response = requests.post(
                "https://openapi.youdao.com/ocrtransapi",
                data={
                    "type": "1",  # Base64类型
                    "q": image_base64,
                    "from": from_code,
                    "to": to_lang_code,
                    "appKey": dify_config.YOUDAO_APP_KEY,
                    "salt": salt,
                    "sign": sign,
                    "signType": "v3",
                    "curtime": curtime,
                    "render": "1",
                    "docType": "json",
                },
                timeout=30,
            )
            result = response.json()

            # 检查错误码
            if result.get("errorCode") == "0":
                return result.get("render_image", ""), ""
            return "", f"请求失败: {result.get('msg')}"

        except Exception as e:
            return "", f"翻译出错: {str(e)}"

    @classmethod
    def billing_forward(cls, forwarding, path_list, kwargs, auth_header, path):
        """Charge an authenticated request and return the upstream payload without trusting its headers."""
        method = request.method
        if method not in {"GET", "POST", "PUT", "DELETE"}:
            return Response("Method not allowed", status=405, mimetype="text/plain")
        target_url = f"{forwarding.address}{'/'.join(path_list[1:])}"

        data = request.get_data()
        payload = request.get_json(silent=True)
        cache_data = payload if isinstance(payload, dict) else {}
        # calculate user deduction information
        for key, value in request.args.items():
            cache_data[key] = value
        for key, value in request.form.items():
            cache_data[key] = value
        headers = {key: value for key, value in request.headers if key != "Host"}
        money, err = cls.calculate_user_billing_information(kwargs.get("account", ""), forwarding.id, path, cache_data)
        if len(err) > 0 and money == 500:
            return Response(err, status=500, mimetype="text/plain")
        for key, value in json.loads(forwarding.header):
            headers[key] = value
        # Set Cookie - 移除Bearer前缀
        token = auth_header.replace("Bearer ", "") if auth_header.startswith("Bearer ") else auth_header
        headers["cookie"] = f"x-token={token};"
        # Disable gzip compression
        headers["Accept-Encoding"] = "identity"
        try:
            resp = requests.request(
                method,
                target_url,
                headers=headers,
                data=None if method == "GET" else data,
                params=request.args,
                allow_redirects=False,
                timeout=30,
            )
        except requests.RequestException:
            logging.warning("Draw forwarding request failed")
            return Response("Forward request failed", status=500, mimetype="text/plain")

        # Only local policy sets response headers. Never render upstream markup on the Console origin.
        response = Response(resp.content, status=resp.status_code, content_type="application/octet-stream")
        media_type = resp.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if media_type == "application/json" or (media_type.startswith("application/") and media_type.endswith("+json")):
            response.mimetype = "application/json"
            body = response.get_json(silent=True)
            if isinstance(body, dict):
                metadata = body.setdefault("metadata", {})
                if isinstance(metadata, dict):
                    usage = metadata.setdefault("usage", {})
                    if isinstance(usage, dict):
                        usage["total_price"] = money
                        response.data = json.dumps(body)
        elif media_type in {"image/png", "image/jpeg", "image/gif", "image/webp", "text/plain", "text/event-stream"}:
            response.mimetype = media_type
        else:
            response.headers["Content-Disposition"] = "attachment"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Methods"] = "POST, GET, OPTIONS, DELETE"
        response.headers["Access-Control-Max-Age"] = "3600"
        response.headers["Access-Control-Allow-Headers"] = "x-requested-with,Authorization,token, content-type"
        response.headers["Access-Control-Allow-Credentials"] = "true"
        return response
