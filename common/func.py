"""
專門放一些共用方法
"""

import uuid
import pyotp
from cryptography.fernet import Fernet
from exchange.settings import FERNET_KEY
from django.conf import settings


def generate_hex_uuid():
    return uuid.uuid4().hex

def generate_encrypted_totp_secret():
    secret = pyotp.random_base32()

    fernet = Fernet(FERNET_KEY)
    encrypted_secret = fernet.encrypt(secret.encode())
    return secret, encrypted_secret

def verify_totp(user_totp_secret, totp):
    if settings.DEBUG:
        return True
    return pyotp.TOTP(user_totp_secret).verify(totp, valid_window=1)

def format_decimal(value):
    """
    將Decimal轉成字串，並去除多餘的零
    normalize() 去除多餘的零，但會轉成科學記號，類似1.2E+7
    用format將科學記號格式化輸出成小數
    """
    return format(value.normalize(), 'f')
