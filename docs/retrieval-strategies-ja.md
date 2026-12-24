# 検索ストラテジー

このドキュメントでは、mrag に実装されている 5 つの検索ストラテジー（retrieval strategy）について解説します。

検索ストラテジーは「インデックスされたチャンクに対して検索する方法」を決める設定です。ドキュメントの種類やクエリの傾向（自然文かキーワード列か、表記揺れがあるかなど）によって、mragではナレッジベースの性質に応じて複数の検索ストラテジーを適用することが可能です。

mrag では `profiles/<profile-name>.yaml` の `retrieval.strategy` フィールドで戦略を指定します。


## 5 つの戦略

| 戦略 | ひとことで言うと | 必要なもの |
|------|------------------|------------|
| `keyword` | SQLite FTS5 BM25 による語彙ベースの全文検索 | SQLite のみ |
| `vector` | Qdrant のコサイン類似度によるベクター類似検索 | Qdrant + Embedding Model |
| `hybrid` | `keyword` と `vector` の結果を融合（デフォルト） | Qdrant + Embedding Model |
| `xhybrid` | `hybrid` の keyword 側が、質問の語を AND で結んで何も見つからないとき、質問を読み直す | Qdrant + Embedding Model／tokenizer が `vaporetto` |
| `parent_child` | 子チャンクで検索し親チャンクで返す Small-to-Big 方式 | Qdrant + Embedding Model／`chunking.strategy: parent_child` と必ずペア |

ざっくりとした選び方：

- **クエリに一致する単語・専門用語をピンポイントで引きたい** → `keyword`
- **表記揺れや言い換えに強くしたい・自然文クエリを使いたい** → `vector`
- **どちらの強みも欲しい・最初に試すならこれ** → `hybrid`
- **質問が日本語の文で届き、`hybrid` が vector だけで答えていることが多い** → `xhybrid`
- **長文ドキュメントで広い文脈ごとヒットを返したい** → `parent_child`

> `parent_child` を選ぶ場合は、`chunking.strategy` も `parent_child` に合わせる必要があります（片方だけ設定するとプロファイル検証エラーになります）。


## `keyword` — BM25 によるキーワード検索

SQLite FTS5 の BM25 スコアリングを使った、語彙ベースの全文検索です。Qdrant も Embedding Model も不要で、軽量に動きます。

```yaml
retrieval:
  strategy: keyword
  top_k: 8                 # 最終的に返す件数
```

挙動：

1. クエリテキストを NFKC 正規化（インデックス時と同じ正規化を適用）
2. FTS5 トークナイザー（vaporetto または trigram）を経由して `MATCH` クエリを実行
3. BM25 スコアの良い順に最大 `top_k` 件を返す

得意・不得意：

- **得意**：固有名詞や型番、コマンド名など、表記が固定された語彙の検索
- **不得意**：言い換えや同義語（「メモリ」と「RAM」など）。語彙そのものがチャンク内に出現しないとヒットしません

> vaporetto トークナイザーでは、クエリをチャンクの索引と同じトークナイザーで分かち書きし、日本語の機能語（`の`・`は` などの助詞、`です` などの助動詞、`何` などの疑問詞）を除いたうえで、残った語がすべてチャンクに含まれること（AND）を求めます。`温度センサの基本仕様は何ですか` は `温度`・`センサ`・`基本`・`仕様` の検索になり、空白で区切る必要はありません。機能語だけの質問は 0 件を返します。1.5.0 より前は空白のない連続テキストが 1 つのフレーズ扱いになり、自然文の質問はほぼヒットしませんでした。trigram と porter では、空白で区切った各語が従来どおり 1 つのフレーズです。


## `vector` — 埋め込みベクトルによる意味検索

Embedding Model で計算した埋め込みベクトル同士のコサイン類似度を Qdrant で検索します。

```yaml
retrieval:
  strategy: vector
  top_k: 8
```

挙動：

1. クエリテキストのベクトル化（インデックス時と同じモデル。プロファイルが `embedding.query_prefix` を設定していればその後ろに置く）
2. Qdrant にコサイン類似度で問い合わせ、上位 `top_k` 件を取得
3. 各ヒットの `chunk_id` から SQLite で本文を引き、結果として返す

得意・不得意：

- **得意**：表記揺れ・同義語・言い換えに強い。自然文クエリでも意味的に近いチャンクを拾える
- **不得意**：固有名詞や型番など「文字列として一致してほしい」検索。意味は近いが指している対象が違う候補が混ざりやすい

> ベクター検索はクエリ側の NFKC 正規化を行いません。多言語モデル（bge-m3 など）は半角全角や異体字の影響を受けにくいですが、極端に特殊な文字を含むクエリでは結果が微妙にぶれる可能性があります。

### task prefix

埋め込みモデルの中には、入力ごとに task prefix を付けて学習され、prefix が無いと精度が落ちるものがあります。`mrag init` が書き込む EmbeddingGemma 2 は検索クエリの前に `task: search result | query: ` を期待し、これを付けずに測った 2 つのコーパスではどちらも `bge-m3` を下回りました。prefix はプロファイルの 2 つの設定で指定します。

```yaml
embedding:
  model: embeddinggemma-2:740m-q8_0
  query_prefix: "task: search result | query: "   # mrag init が書き込む
  # document_prefix: "title: {title} | text: "      # 新しいプロジェクトでは未設定
```

- **`query_prefix`** はクエリを埋め込むときにその前に置きます。対象は `vector`、`hybrid` と `parent_child` の vector 側、`mrag eval` です。keyword 側は書かれたままのクエリで検索します。保存済みの vector はこの設定に依存しないので index identity には含まれず、変えても何も作り直しません。
- **`document_prefix`** はチャンクを埋め込むときにその前に置きます（contextual augmentation の context よりさらに前）。中の `{title}` は拡張子を除いたファイル名（無ければ `none`）に置き換わり、モデルカードの `title: {title} | text: ` の形になります。設定すると index identity に含まれるので、設定・変更すると index は作り直しになります。`mrag documents sync` でファイル名を変えると、次の `mrag index` でその文書が作り直され、title も新しい名前になります。新しいプロジェクトでは未設定です。測定では title 付きの形は 1 つのコーパスで効き、人が判定した質問では悪化させました。

どちらも省略できます。未設定ならテキストは書かれたまま埋め込まれます。mrag 1.6.0 より前に書かれたプロファイルはすべてこの動作で、prefix を取らない `bge-m3` もこれを必要とします。保存されるチャンクの variant、FTS5 の index、検索結果にはどちらの prefix も入りません。prefix は 1〜256 文字で、`{title}` は `document_prefix` の中にだけ、1 回まで書けます。


## `hybrid` — keyword + vector の融合（デフォルト）

`keyword` と `vector` をそれぞれ独立に走らせ、その結果を**融合**して 1 つのランキングにまとめます。多くのナレッジベースで最初に試すべきストラテジーです。

```yaml
retrieval:
  strategy: hybrid
  fusion: rrf              # rrf | weighted
  top_k: 8                 # 融合後に返す最終件数
  dense_top_k: 20          # vector 検索段階で取得する候補数
  keyword_top_k: 20        # keyword 検索段階で取得する候補数
```

挙動：

1. `vector_search()` を `dense_top_k` 件取得
2. `keyword_search()` を `keyword_top_k` 件取得
3. 設定された融合方式で結果を統合
4. 統合後の上位 `top_k` 件を返す

### 融合方式 — `rrf`（デフォルト）

**Reciprocal Rank Fusion**。順位（rank）だけを使うシンプルかつ堅牢な融合方式です。各リストでの順位の逆数を足し合わせる方式で、スコアスケールが異なる検索手法を組み合わせるのに向いています。

- 重み調整は不要（順位ベースなのでスコアの絶対値に依存しない）
- 多くのケースで `weighted` より破綻が少なく、迷ったらこれ

> RRF はスコアが構造的に小さい値（最大でも 0.03 程度）に圧縮されます。`Score stats` の数値が小さいのは仕様であり、検索精度の良し悪しとは関係ありません。

### 融合方式 — `weighted`

`vector` と `keyword` のスコアをそれぞれ [0, 1] に正規化し、重みをかけて加算する方式です。「vector を重めに見たい」「keyword を効かせたい」といったバイアスを明示できます。

```yaml
retrieval:
  strategy: hybrid
  fusion: weighted
  weights: [0.3, 0.7]      # [vector, keyword] の順。合計 > 0 であれば値の意味は相対比
  top_k: 8
  dense_top_k: 20
  keyword_top_k: 20
```

- `weights` は `[vector, keyword]` の順で 2 要素必須
- 負の値や有限でない値（`.nan`、`.inf`）を含む指定と、合計が 0 になる指定はバリデーションエラー
- `weights` は検索時のパラメータなので、変更しても再インデックスは不要

### 融合スコアの同点

どちらの方式でも完全な同点はふつうに起きます。`vector` のリストの 1 位と `keyword` のリストの 1 位が、互いに相手のリストに無いとき、2 つは完全に同じスコアになります。1.7.0 からは、このような同点は、まず**両方のリストがその文書（のいずれかの chunk）を返した**結果が先になり、それも同じなら `vector`、次に `keyword` のリストで先に上位に来た結果が先になります。1.7.0 より前は後者だけだったので、このような同点は常に `vector` 側が先でした。同点の順は ID に依らないので、同じファイルから作った project ならどの project でも同じ順になります。


## `xhybrid` — 文で書かれた質問のための `hybrid`

`hybrid` の keyword 側は、質問の内容語をすべて AND で結びます。短いクエリはそれでチャンクを見つけます。文で書かれた質問（`貸出期間の延長は何回まで認められていますか`）は、1 つのチャンクに質問の語がすべて入っていることを求めることになり、たいていそういうチャンクはありません。keyword 側は何も返さず、検索は vector だけで行われます。

`xhybrid` は、そういう質問をもう一度検索します。tokenizer が `vaporetto` のプロジェクトで使えます。`trigram`・`porter` では拒否されます（`needs the vaporetto tokenizer`）。

```yaml
retrieval:
  strategy: xhybrid
```

挙動：

1. keyword 側は `hybrid` と同じに検索します。**何か見つかれば、検索は結果の 1 件 1 件まで `hybrid` と同じです。**
2. 何も見つからなければ、質問を**複合語**として読みます。漢字・カタカナ・ラテン文字の続き（`貸出期間`、`延長`）をそれぞれ句として検索し、OR で結びます。助詞・疑問詞・数字・記号で続きは切れ、質問に入力された空白でも切れます。
3. リランキングしない検索では、この 2 回目の読み方を 50 件まで（`keyword_top_k` がそれより大きければその件数まで）取り、各チャンクが質問をどれだけ含むかで並べ替えます。すべての複合語とそのほかの内容語を、このナレッジベースとプロファイルでの珍しさで重み付けし、複合語がチャンクの本文に文字どおり現れる割合を足します。チャンクは、その文書の名前（拡張子を除いたファイル名）を前に付けて採点します。質問の語が名前にあってチャンクに無くても、数えられます。上位 `keyword_top_k` 件が次へ進みます。リランキングする検索では並べ替えません。リランカーが候補を自分で並べるためです。
4. vector 側、融合、`top_k` は `hybrid` と同じです。

`hybrid` と `xhybrid` の切り替えに、再インデックスは要りません。どちらの読み方で答えたかは、レスポンスに出ます。

```json
"keyword_arm": { "reading": "compound_phrases", "hits": 20 }
```

`reading` は `segments`（1 で見つかった）か `compound_phrases`（2 が動いた）で、`hits` は keyword 側が融合に渡したチャンクの数です。`mrag search --json` と MCP の `search` は、`xhybrid` のときだけ `keyword_arm` を出します。`POST /api/v1/retrieve` は、ほかの戦略では `null` として出します。`--json` なしの `mrag search` は 1 行で示します。

リランキングなしで `hybrid` と比べた結果：

| 質問 | 答えが 1 位 | 答えが上位に入った | `hybrid` より順位が上がった / 下がった |
|---|---|---|---|
| 3 つのコーパスに対する 420 問。答えの箇所で数える、上位 10 件 | 155 → 233 | 338 → 389 | 190 / 34 |
| 別のコーパスに対する 150 問。答えの文書で数える、上位 8 件 | 78 → 84 | 121 → 126 | 28 / 16 |

570 問のうち 18 問を除いて、1 回目の読み方は何も見つけず、2 回目が動きました。別のコーパスの 150 問では、文書の名前だけを言う 50 問は悪くなり（上がった 3、下がった 9）、内容を尋ねる 100 問は良くなりました（上がった 25、下がった 7）。検索 1 回の時間の中央値は、`hybrid` の 0.07 秒に対して 0.11 秒でした（3 つのコーパス、1 プロセス）。プロファイルを変える前に、自分の質問で確かめてください：`mrag eval "<質問>" --strategy xhybrid` を `--strategy hybrid` と並べます。

しないこと：

- 複合語が一致するのは、インデックスが本文を同じ切り方で切った所だけです。vaporetto は語を前後の文字で切るので、長い語の中にある同じ文字が別の切り方になり、一致しないことがあります。
- ひらがなだけで書かれた語は複合語になりません。英語の質問は、機能語も含めて 1 語ずつの句になります。2 回目の読み方は日本語のためのものです。
- 2 つの読み方が検索するのは、チャンクの本文です。文書のファイル名は、2 回目の読み方で見つかったものを並べ替えるときにだけ使います（1.9.1 から）。チャンクが質問の語を 1 つも含まない文書は、名前では見つかりません。


## `parent_child` — 子で当て、親で返す

小さな子チャンクで精密にヒットさせ、表示は周辺文脈を含む親チャンクで返す Small-to-Big 方式です。**`chunking.strategy: parent_child` と必ずペアで使用**します。

```yaml
chunking:
  strategy: parent_child
  parent:
    strategy: fixed_size
    max_chars: 3000
  child:
    strategy: recursive
    chunk_size: 600
    overlap: 100

retrieval:
  strategy: parent_child
  top_k: 8
  dense_top_k: 60          # 子チャンク → 親チャンクへの集約で減るので余裕を持って
  keyword_top_k: 60
```

挙動：

1. 検索フェーズは内部で `hybrid_search()` が動き、子チャンクを対象にスコアリング
2. ヒットした子チャンクから `parent_chunk_id` を引き、所属する親チャンクの本文に置換
3. 同じ親に属する複数の子がヒットした場合は 1 件に重複排除（最高スコアの子の hit が代表として残る）
4. 上位 `top_k` 件の親チャンクを返す

得意・不得意：

- **得意**：長文ドキュメントで「ピンポイントなクエリで当てたいが、返ってくる文脈は広く欲しい」というケース
- **不得意**：短いドキュメントや短い親チャンクで運用するケース — `parent_child` の構造的なメリットが薄れます

> 重要：`dense_top_k` / `keyword_top_k` は子チャンク段の候補数です。集約で親が重複排除される分、最終 `top_k` より十分大きく（目安 `top_k × 3` 以上）取らないと、結果件数が `top_k` に届かなくなります。ただし、大きくしても親が増えるのはある所までです。融合後の子チャンクは、親に置き換える前に上位 `top_k × 3` 件（リランキングが動くときは `rerank.top_n × 3` 件）で打ち切られます。また、`dense_top_k`・`keyword_top_k` が `top_k` より小さいとプロファイル検証エラーになります（その段を使うすべての戦略で同じです）。

> 注意：`parent_child` プロファイルで `rerank.enabled: true` を併用すると、リランカーが約 3000 文字の親チャンクを 512 トークンに切り詰めるため、スコアの信頼性が低下します。`parent_child` を使う場合はこの点に留意してください。

> `parent_child` のチャンキング側の詳細は [chunking-strategies-ja.md](./chunking-strategies-ja.md#parent_child--検索精度と文脈量の両立) を参照してください。


## デフォルト値の早見表

設定を省略したときに採用される値です。

| フィールド | デフォルト | 意味 |
|------------|-----------|------|
| `retrieval.top_k` | `8` | 最終的に返す件数 |
| `retrieval.dense_top_k` | `20` | `hybrid` / `xhybrid` / `parent_child` で vector 段が取得する候補数 |
| `retrieval.keyword_top_k` | `20` | `hybrid` / `xhybrid` / `parent_child` で keyword 段が取得する候補数 |
| `retrieval.fusion` | `rrf` | `hybrid` と `xhybrid` の融合方式 |
| `retrieval.weights` | `null`（均等） | `fusion: weighted` 時の重み |


## CLI でのストラテジーの切り替え

プロファイル設定を変えずに、検索コマンドのオプションで戦略・件数を切り替えることもできます。

```bash
# 戦略を切り替える
mrag search "クエリ" --strategy keyword
mrag search "クエリ" --strategy vector
mrag search "クエリ" --strategy hybrid
mrag search "クエリ" --strategy xhybrid

# 件数を絞る
mrag search "クエリ" --top-k 3

# リランキングを無効化
mrag search "クエリ" --no-rerank
```

これにより、プロファイルを編集して再インデックスをしなくても、別のストラテジーをその場で試せます。1.7.6 からは、`hybrid`・`xhybrid`・`vector`・`keyword`・`parent_child` のどれでもない戦略は、`--strategy`、リクエストの `strategy` フィールド、プロファイルの `retrieval.strategy` のどこで指定してもエラーになります。`mrag search` と `mrag eval` は `unknown retrieval strategy` を出して exit 1 で終了し、`POST /api/v1/retrieve` は 400 を返します。

`--top-k` を省略した場合はプロファイルの `retrieval.top_k` に従います。プロファイルを変更すれば、毎回オプションを指定しなくてもその件数が反映されます。


## ドキュメント単位の除外

activeな`mrag exclusions` policyは検索strategyと独立して適用されます。keyword、vector、
hybrid、parent-childのすべてがCLI、HTTP API、MCPから対象documentを除外します。
index／reindexも対象をskipするため、strategy変更によるpolicyの迂回や解除はできません。
cleanupと復帰は[ドキュメントの検索除外](./document-exclusions-ja.md)を参照してください。
