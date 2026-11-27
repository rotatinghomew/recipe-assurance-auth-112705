# 异构联邦认证声明与配方签领

配方台和本地身份方的原始业务资料。SAML/OIDC 的声明验真由来源端完成。

## 数据接口

各来源用 UTF-8 的 JSON 数组交付，各文件保留来源自己的标识。索引给出各路资料的归属。逗号连接的字段表示同一记录中的多项取值，`null` 表示来源没有提供相应信息。时间字段采用索引所列起点后的分钟数；事件先后按相关来源给出的时刻理解，数组位置仅用于陈列。所有人员、机构和业务编号仅供本地演练。
字段名用原系统的英文约定。请求状态以各端交付的原始记录为准，包含证据引用的字段并非可用凭据。

| 文件 | 来源 | 约定 |
| --- | --- | --- |
| `identity.json` | 机构名录 | issuer 和 subject 联合标识站外登录；person 是名录核定的内部人员。 |
| `methods.json` | 配方台身份管理员 | 每条映射只适用于该身份方；expires_after 以认证发生时刻为起点。 |
| `assertions.json` | 本地登录方 | factors 中各项为原方法名@真实交互时刻；没有 request 的证据来自常规登录。 |
| `recipes.json` | 测土配方台 | created 是待办准备时刻；collected_at 可为空，指确曾发出原件的时刻。 |
| `corrections.json` | 认证来源管理员 | 该更正仅撤去指定方法的强核验依据。 |
| `assurance_policy.json` | 配方台业务约定 | actual_factors 是同一次可证实的交互所需的不同类别，max_age 含上限时刻。 |
| `step_up.json` | 配方台交互登记 | 身份方切换用 opened 表明对应的交互实际启用时刻。 |

## 本地运行

使用 Python 3.11 标准库。启动只读资料服务后可查看各来源当前准备好的输入文件：

```sh
python3 -m http.server 8765 --bind 127.0.0.1 --directory feeds
```

资料目录为 `http://127.0.0.1:8765/index.json`。

```sh
python3 -m unittest discover -s tests -v
```

测试核对演练资料的字段、索引及来源间的引用。
