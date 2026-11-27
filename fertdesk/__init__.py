"""县农资测土平台：联邦认证声明的本地身份保证与配方签领。

本包只消费已经由来源端验真的 SAML/OIDC 声明 JSON，按配方台自己的
保证规则（assurance_policy）解释各登录方的原始认证方法，不直接把
任何登录方声称的等级当作本地权限。
"""

from .clock import parse_origin, to_iso

__all__ = ["parse_origin", "to_iso"]
