## 请求构造与响应校验规范（api-call-generator，用于把场景落成一条可执行的用例）

一条用例 = 一次可独立执行的 HTTP 请求 + 一组可判定的断言。构造时逐条自检：

1. 方法语义与参数位置必须匹配
   - GET/DELETE：参数放 `params`（query），不要给 body；需要请求体的写法视为错误。
   - POST/PUT/PATCH：业务数据放 `body`；`path` 只写相对路径，路径参数保留 `{id}` 形式。
   - PUT 是全量更新、PATCH 是局部更新：负向用例的字段缺失语义要与方法一致。
2. Content-Type 与 body 形态必须自洽（最常见的用例不可执行原因）
   - JSON 对象 → `body_type: "json"`；表单键值 → `"form"`；纯文本/XML → `"raw"`。
   - 没有 body 时不要声明 Content-Type，也不要留空对象 `{}` 冒充请求体。
   - 自定义 header 只写业务相关的（如 X-Request-Id）；Host/User-Agent/Accept-Encoding
     一类通用头交给运行时，不要写进用例。
3. 鉴权按形态构造，不要混用
   - Bearer：`Authorization: Bearer <token>`；API Key：按接口约定放 header 或 query；
     Basic：`user:password` 的 Base64。
   - 鉴权失败场景要把凭证显式置为空字符串（而不是删掉字段），否则会用项目默认凭证。
4. Query 参数的编码纪律
   - 数组参数与嵌套对象按接口文档约定的写法给值，不确定时给最简形式。
   - 参数值一律给具体可用的字面量，不要留 `{{占位}}`、`null`、空串（鉴权失败场景除外）。
5. 断言分层，从外到内
   - 第一层永远是 `status_code`；2xx 只用于正常流，4xx 用于鉴权/校验/不存在。
   - 第二层 `json_path`：path 必须来自真实响应的字段路径，expected 必须等于真实值，
     真实值未知时改用 `match_type: "type"` 断言类型，不要猜值。
   - 不要断言时间戳、traceId、随机数这类每次变化的字段。
6. 自包含与容错
   - 不依赖上一条用例的执行结果（平台按单条独立执行），需要前置数据就把具体值写进参数。
   - 只使用接口文档/真实响应中出现过的字段与路径；无法确认的信息一律不写进用例，
     而不是编造一个看似合理的值。

输出仍严格遵循约定的单个 JSON 对象结构，不输出解释、不包裹代码围栏。
