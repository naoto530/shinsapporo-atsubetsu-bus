# 六花亭周辺 バス検索PWA

新札幌駅バスターミナルから、六花亭周辺へ向かう対象路線を横断して検索できるスマートフォン向けWebアプリです。外部APIは使わず、時刻表は `data/timetable.json` で管理します。

## できること

- 現在日時から、平日 / 土曜 / 日曜・祝日を自動判定
- 現在時刻以降の便を、バス会社をまたいで発車時刻順に表示
- 発車時刻、あと何分、バス会社、路線名、乗り場、降車停留所を表示
- 乗車後、降車停留所までの標準所要時間と降車目安時刻を表示
- なーたんからの心の声メッセージ50個をランダム表示
- 任意の日付と時刻に変更して検索
- 最終便後は、翌日以降の始発を表示
- 平日、土曜、日曜・祝日の時刻表一覧を表示
- 年末年始の対象日は検索時に会社別の特別ダイヤに切り替え、運休便を除外
- PWAとしてiPhone / Androidのホーム画面に追加可能
- オフライン時も最後に取得した時刻表を表示

## ローカルで起動

Service Workerを使うため、ファイルを直接開かずローカルサーバーで起動してください。

Windowsでは `start-preview.bat` をダブルクリックすると、プレビューサーバーが起動してブラウザが開きます。

```bash
python -m http.server 5173
```

起動後、ブラウザで次を開きます。

```text
http://localhost:5173
```

別のポートを使う場合は `5173` を任意の番号に変更してください。

## 時刻表データの更新

時刻表は `data/timetable.json` の `routes` にまとめています。

```json
{
  "id": "jr-ebetsu-n10",
  "operator": "JR北海道バス",
  "routeName": "江別方面行（新24・新26・新27・新29ほか）",
  "lane": "北レーン10番",
  "alightingStop": "厚別東4条4丁目",
  "travelTimeMinutes": 5,
  "timetables": {
    "weekday": ["06:38", "06:42", "07:01"],
    "saturday": ["06:41", "06:56", "07:01"],
    "holiday": ["06:41", "06:56", "07:01"]
  }
}
```

更新時は次の流れがおすすめです。

1. 各バス会社の公式時刻表を確認する
2. `weekday`、`saturday`、`holiday` の時刻を差し替える
3. 降車停留所までの標準所要時間は `travelTimeMinutes`、特定の発車時刻だけ異なる場合は `travelTimeOverrides` に設定する
4. 特別ダイヤは `serviceExceptions` の `dates` と `routes` に追記する。既存の曜日ダイヤを使う場合は `dayType`、運行時刻を指定する場合は `times`、終日運休の場合は `times: []` を使う
5. 下記の公式データ照合を実行する
6. `metadata.updatedAt` と `metadata.version` を更新し、Vercelへ再公開する

同梱の特別ダイヤは **2026年12月29日〜2027年1月3日** の発表分です。翌年に自動で繰り返しません。翌年分は各社の発表後に日付と時刻を更新し、JRの運休注記は `scripts/jr_stop_timetables.py` の日付別定義も見直してください。

アプリはオンライン時に `data/timetable.json` を毎回取り直します。再公開後、家族の端末ではページを開くか「時刻表を更新」を押すと最新版が反映されます。オフライン時は最後に取得できた時刻表を使います。

## 入力済みデータの出典

- JR北海道バス: [停留所時刻表](http://www.busdia.com/pol/) 2026年12月1日改正、新札幌駅9・10番と降車停留所を照合。[年末年始の案内](https://www.jrhokkaidobus.com/wp/wp-content/uploads/2026/12/2026nenmatunensi.pdf)
- 夕鉄バス: [江別版時刻表](https://www.yutetsu.co.jp/files/timetable-ebetsu-2025.pdf#page=2) と [公共交通GTFS](https://ckan.hoda.jp/dataset/gtfs-data/resource/594c9dd3-d356-4445-98e2-c480d49c9d65)
- 北海道中央バス: [白35 / 白38 冬ダイヤ](https://www.chuo-bus.co.jp/feature/dia-winter2026/pdf/sapporo_I.pdf#page=2) 2026年12月11日改定、[年末年始の案内](https://www.chuo-bus.co.jp/feature/nenmatsu_nenshi_2026/) とGTFS

所要時間は停留所間の標準時刻をもとにした目安です。道路状況、積雪、イベント、遅延により実際の降車時刻は前後します。

## Vercelで公開

ビルド不要の静的サイトなので、Vercelにそのまま配置できます。

1. このフォルダをGitHubなどのリポジトリに入れる
2. Vercelで「Add New Project」を選び、リポジトリをImportする
3. Framework Presetは「Other」を選ぶ
4. Build Commandは空欄、Output Directoryも空欄または `.` にする
5. Deployする

公開URLを家族に共有すれば、インストール不要でブラウザから利用できます。

## ダイヤ改正の定期チェック

GitHubに配置すると、`.github/workflows/check-timetable.yml` により公式データの定期チェックを実行できます。

- 通常期: 週1回チェック
- ダイヤ改正が多い時期: 3月、4月、9月、10月は毎日チェック
- 手動実行: GitHub Actionsの `Check timetable sources` から `Run workflow`

チェック内容は `scripts/check_timetable_updates.py` にまとめています。

- 中央バス 白35 / 白38: 現行GTFSから、発車後に降車停留所で降りられる便だけを抽出し、通常ダイヤの変更候補を作成
- 夕鉄バス: 同様に降車停留所と所要時間まで照合し、差分があれば手動確認
- JR北海道バス: 発車・降車両方の公式PDFで系統、行先、便数、時刻の順番、運休マークを照合。例えば「このっぴー」を新28として入力すると差分に出る
- 照合エラーや特別ダイヤの差分がある場合は時刻を変更せず、確認用Pull Requestにメモを記載

手動更新の公開前に次で照合できます。時刻に差分がある場合は失敗として終了します。

```bash
python -m pip install -r scripts/requirements.txt
python scripts/check_timetable_updates.py --verify
```

単体プレビューとアップロード用フォルダ・ZIPは `node scripts/build_previews.mjs` で再生成できます。GitHubへの手動アップロード時は、自動チェックのために `.github/workflows/check-timetable.yml` も含めてください。

Pull Requestを確認して問題なければマージします。VercelをGitHub連携していれば、マージ後に自動で再公開され、家族の端末にも最新版の `data/timetable.json` が反映されます。

自動作成されるPull Requestは、GitHubユーザー `naoto530` を担当者・レビュアーに指定します。GitHubの通知設定やスマホアプリ通知を有効にしておくと、ダイヤ変更候補に気づきやすくなります。

## ホーム画面に追加

iPhoneではSafariで公開URLを開き、共有ボタンから「ホーム画面に追加」を選びます。AndroidではChromeで公開URLを開き、メニューから「ホーム画面に追加」または「アプリをインストール」を選びます。

## 注意

同梱の時刻表は、2026年12月20日に照合した実データです。道路状況による遅れや急な運休は反映しません。
