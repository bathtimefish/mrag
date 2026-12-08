# ディレクトリの再帰追加

ディレクトリツリー内の各ファイルを独立したmragドキュメントとして登録する場合は、
`mrag add <DIRECTORY> --recursive`を使用します。再帰追加が行うのは抽出とcatalog登録までで、
`mrag index`を暗黙には開始しません。

対応するsource fileはplain text（`.txt`）、Markdown（`.md`）、`.markdown`です。
関係のない形式も含むtreeではinclude ruleを指定してください。

mragはドキュメント変換を行いません。変換engineが必要な形式 — `.pdf`、`.html`、
`.htm`、`.docx`、`.pptx`、`.xlsx` — は`requires external conversion to Markdown`
として`failed` itemにreportされます。先に変換し（PDFはdocling、Office形式は
MarkItDown）、生成されたMarkdownを追加してください。変換できないfileが1件あっても
実行は止まりません。残りのsourceは取り込まれ、exit codeは3になります。

## 安全な実行フロー

最初に対象をpreviewします。globはshellではなくmragにそのまま渡すためquoteしてください。

```bash
# mrag.dbとdata/documents/を変更せずに対象を確認
mrag add /path/to/documents --recursive --dry-run --json \
  --include '**/*.md' --include '**/*.markdown' --include '**/*.txt' \
  --exclude 'drafts/'

# 確認した同じ条件を適用
mrag add /path/to/documents --recursive --json \
  --include '**/*.md' --include '**/*.markdown' --include '**/*.txt' \
  --exclude 'drafts/'

# indexは別の明示的なstage
mrag index
```

directoryを`--recursive`なしで指定すると拒否されます。`--include`、`--exclude`、
`--hidden`、`--follow-symlinks`、`--dry-run`、`--strict`などのdirectory専用optionも、
単一file sourceには指定できません。

## pathの選択

matchには、指定したsource rootからの相対pathをPOSIX形式へ正規化して使用します。
candidateとreport itemはこの相対pathでsortされるため、同じtreeから決定的なreportが
得られます。

選択順序は次のとおりです。

1. 1つ以上の`--include`があれば、いずれかにmatchするpathだけを残す。
2. `--exclude`にmatchするpathを必ず除外する。
3. source root直下の`.mragignore`を記述順に適用する。後続の`!pattern`は、先行する
   `.mragignore` ruleによる除外を解除できるが、`--exclude`は上書きできない。

`--include`と`--exclude`はrepeatableです。`*`は1つのpath component内、`**`はdirectoryを
またいでmatchし、`?`は1文字にmatchします。末尾`/`はdirectory subtreeを表し、`/`を含まない
patternは任意の深さにある同名pathへmatchします。

`.mragignore`の例：

```gitignore
# 生成物とdraftを除外
generated/
drafts/

# review済みの1件だけ戻す
!drafts/approved.md
```

`.mragignore`は1 MiB以下のUTF-8 regular fileである必要があり、symlinkは使用できません。
ignore file自体は取り込まれません。

## traversalの安全策

- dotで始まるpath componentはdefaultでskipします。含める場合だけ`--hidden`を指定します。
- symlinkはdefaultでskipします。信頼できるtreeでのみ`--follow-symlinks`を指定してください。
  mragはdirectory cycleを検出し、同じcanonical file targetを最大1回だけ取り込みます。
- projectの`data/` subtreeはsymlink aliasを含め常にskipします。その配下をsource rootにする
  指定も拒否し、mrag自身の保持成果物を再取り込みすることを防ぎます。
- projectの`identities/`ディレクトリは、project外のsource(`identities/external/...`)と
  元のpathが分からない文書(`identities/legacy/...`)にmragが付ける名前のために予約されて
  います。常にskipし、その配下をsource rootにする指定は拒否し、配下のfileを単独で追加すると
  `source_identity_reserved_path`で拒否します。`mrag init`がREADMEを置き、ディレクトリが
  無い場合は書き込みを伴う次の`add`が作り直します。
- Linux と macOS では名前に使える`\`を含むfile名・ディレクトリ名(`a\b.md`)は、
  単独でも再帰の追加の中でも`source_identity_not_portable`で拒否します(再帰の追加では
  ほかのfileは追加します)。mragはどのOSでも`\`をpathの区切りとして読むので、そのままでは
  `a/b.md`と同じidentityになり、その文書を置き換えてしまいます。追加するにはfile名を
  変えてください。
- projectがrootに自分のために置いているものも、常に黙ってskipします: `mrag.yaml`、
  `kb_information.yaml`、`mrag.db`(と並びの`mrag.db-*`)、ディレクトリの`profiles/`・
  `qdrant/`・`logs/`・`cache/`です。文書を置いているディレクトリがそのままprojectでも
  ある場合に`mrag add . --recursive`を実行すると、文書だけが取り込まれます。これらの名前が
  projectのものであるのはroot直下だけで(`docs/profiles/`は普通のディレクトリです)、
  その配下をsource rootにする指定は拒否します。1.7.3より前は、これらのfileを失敗した
  sourceとして数え、`profiles/context_prompt.txt`を文書として取り込んでいました。
- regular file以外は無視します。

## duplicateと置換

content identityにはSHA-256を使用します。内容が登録済みのfileは、同じ元ファイル・
別のパス・source identity導入前から移行した文書のいずれに一致しても`skipped_duplicate`
としてreportされ、errorにはなりません。登録済みの元ファイルの内容が変わった場合は、
同じ document ID のまま抽出物を更新します。同一contentを再抽出する必要がある場合だけ
`--force`を指定してください。document IDは保持され、内容で一致した文書は自身の
source identityを保ちます。外部ディレクトリの追加時は不透明な root key を登録し、
後から単一ファイルとして追加しても同じ元ファイルを見つけられます。

fileは1件ずつ読んで抽出し、その後1件ずつ永続化します。並列に動く処理はありません。
最終reportは相対pathの安定順を維持します。

## JSON reportとexit code

自動処理では`--json`を使用してください。summaryとcandidateまたはscan issueごとのitemを
含む1つのobjectを出力します。

```json
{
  "schema_version": 1,
  "command": "add",
  "status": "partial",
  "summary": {"added": 4, "skipped": 2, "failed": 1, "cancelled": 0},
  "items": [
    {"source": "manuals/a.md", "status": "added", "document_id": "...",
     "original_sha256": "...", "warnings": [], "error": null},
    {"source": "manuals/b.md", "status": "skipped_duplicate", "document_id": "...",
     "original_sha256": "...", "warnings": [], "error": null},
    {"source": "manuals/c.pdf", "status": "failed", "document_id": null,
     "original_sha256": null, "warnings": [],
     "error": {"code": "prepare_failed",
               "message": "Unsupported file type: .pdf (requires external conversion to Markdown)"}}
  ],
  "index_started": false,
  "recursive": true,
  "dry_run": false
}
```

`original_sha256`は、再帰追加の`added`と`skipped_duplicate`のitemではfileのSHA-256、
それ以外のitemでは`null`です。`warnings`は文字列のlistで、報告するものがなければ空です。
`--dry-run`では、追加を試みるfileは`status: "planned"`になり、対応していない形式のfileは
code `unsupported_source`の`failed`になります（`--dry-run`なしでは`prepare_failed`）。
top-levelの`status`は`success`、`partial`、`error`（全itemが失敗）、`cancelled`の
いずれかです。

scanが拒否するsource root — `data/`、`identities/`などproject自身のdirectoryの配下、
`--follow-symlinks`なしのsymlink directory、不正な`--include`／`--exclude`のglob、使えない
`.mragignore` — は、code `directory_scan_failed`の`failed` item 1件としてreportされ、
exit codeは1です。sourceが存在しない場合、作業directoryが初期化済みprojectでない場合、
使用方法が不正な場合はreportを出さず、`--json`では
`{"schema_version": 1, "command": "add", "status": "error", "error": {"code": "...", "message": "..."}}`
を出力します。

| exit code | 意味 |
|---:|---|
| `0` | failed itemなし。addedとduplicate skipの両方を含む場合がある。 |
| `3` | defaultのbest-effort modeで部分成功。成功したdocumentは登録済みのまま。 |
| `1` | 全itemが失敗（拒否されたsource rootは失敗item 1件）、または`--strict`指定中に1件以上失敗。sourceが存在しない場合と、初期化済みprojectの中で実行していない場合も1。 |
| `2` | CLIの使用方法が不正。 |
| `130` | 中断された。実行はファイルの境界で止まった。下記参照。 |

`--strict`が変更するのはexit codeであり、投入をatomicにはせず、先に成功したdocumentを
rollbackしません。失敗原因の修正後に再実行すると、`--force`を指定しない限り以前の成功分は
安全に`skipped_duplicate`になります。

## 実行を止める

再帰追加は `SIGINT`（Ctrl-C）または `SIGTERM` — `timeout`、cron、systemd、service wrapper
が送るもの — を受け取ると、次のファイルの境界で止まります。追加済みのファイルは保たれ、
到達しなかったファイルは `cancelled` として報告され（`summary.cancelled` に数えます）、
report は `status: "cancelled"`、exit code は 130 です。もう一度実行すれば残りが完了し、
先の成功分は `skipped_duplicate` になります。2 回目のシグナルは report なしで即座に
プロセスを終了します。

ingestion reportを確認してから`mrag index`を実行してください。add → index → searchの全体像は
[チュートリアル](./tutorial-ja.md)を参照してください。
