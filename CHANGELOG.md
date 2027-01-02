# Changelog

This file records the user-visible changes of each release. The PyAppify launcher
reads it for the update notes shown on the About page; when a version has no entry
here, it falls back to that version's commit messages.

Format: `## <version>` starts a version, `- ` starts one change. The About page
lists the entries of **every** version between the installed one and the target.

## v0.4.6

- 降旗千红纱's talent "玩游戏" now plays automatically and closes the popup when out of tickets, instead of stalling.
- Fixed "没有可喝的饮料" being shown when focus potions are available: focus is now read from the top-right potion pill, and the item detail layer is no longer mistaken for a failed drink.
- Fixed shop supply boxes (e.g. 豪华补给箱) being reported as unknown after a banner covers them (the "补给" in real names is no longer stripped).

## v0.4.5

- Shop catalog adds "Real5现实引擎" (style-exclusive priority for all styles, same tier as 鹿神护符, does not break the 120 reserve).
- Training-style gacha adds the six "升级包 / 升级包+ / 升级包++" cards (bought only by training style), with style-exclusive cards ordered: 训练增强 > 升级包 > 器材暴击 > 器材熟练度.
- Fixed shop items like "超·白神的训练手册" being reported as unknown and pausing, and 30-coin items being read as 300 (detail regions split, prices verified against the purchase bar).
- Fixed all-zero subject scores on the extra-training page: when there are no building bonuses, subjects are now ranked by attribute net gain and people multiplier.

## v0.4.4

- 这个版本大幅改动了商店的识别逻辑，大大提升了识别质量，同时根据群友意见大量修改了逻辑，感谢各位群友的帮助，祝大家新年快乐！
- Winter shop now reads both pages before choosing what to buy: it checks page 1 again before leaving, remembers remaining items for next visit, and no longer stalls buying blue cards after free items.
- Shop details: leaves immediately when sold out; confirms via item details when cards are covered by bubbles; buys stamina recovery from low to high; buys only stamina items in week 1; fixed the 白神 shop chooser being treated as gacha.
- Subject selection: candidates require teammate icons again (consistent between old and winter pages; frame-only subjects are excluded), fixed winter icon detection, and waits a bit longer after selecting a subject before reading the failure rate.
- Fixed yellow event cards misreading "获得<skill>" as a generic effect and choosing stamina over a skill: skills now win over stamina again.
- Winter building-material weights adjusted: non-style buildings and extreme/severe-cold reduction go from 50% to 80% so they are not over-penalized.
- Clicking anywhere on toast labels now dismisses them; no need to find the small X.

## v0.4.3

- Simplified the start guide: the initial image is now the rest-room + teammate-select split screen; after tapping Start it recognizes captain and style and closes once done, without the note/equipment guide pages.
- Fixed the calendar page not closing: taps now hit the top-right X center using measured coordinates.
- Fixed captain-recognition failure not being re-tried after stop and start.
- Winter gacha adds newly registered cards, separates number-type and mechanic-type enhancements, and decides by negative type; unknown content now pauses with a notice.
- Fixed the 40 stamina-clear threshold not migrating for old saves (30 upgrades to 40 automatically); fixed the installed build's unknown-content pause not actually pausing.
- Winter lantern event (3 choices): picks stamina when the stamina gap is ≥60, otherwise allowance.
- Fixed "IPC" capitalization on the welcome page; upgraded ok-script to 3.0.37.

## v0.4.2

- Fixed captains 稻叶杏里, 林原树里 and 日向巡 not being recognized on a new run: the roster now includes these three characters.
- Fixed the low-focus popup opening and closing repeatedly: the main button is now read as "确认" per the actual screen, and the task stops with a notice when it cannot be found.
- Fixed the start guide sticking on "正在识别队长和流派…" when taking over mid-run: it closes automatically once recognition finishes.

## v0.4.1

- Fixed MuMu 15 emulators always failing with "Screencap image decode error": capture now retries through alternative channels and remembers the working one; emulator instance detection no longer errors out.
- Fixed training getting stuck: the gacha "attribute boost" transition page is no longer intercepted, the calendar popup can be closed, and starting from the lobby is no longer mistaken for taking over mid-run.
- When the failure rate cannot be read, training continues with the next-best subject instead of resting for the day (an explicit over-limit value still rests).
- Fixed the two fixed yellow option cards being matched by the old rule first, which picked the wrong card.

## v0.4.0

- Added a training start guide screen and improved the start flow. The usage guide pops up again after updating; if the update note is unclear you can read it on the About page.
- The Monitor page no longer shows the "指定流派 / 指定队长" text labels, keeping only the style and captain dropdowns; a new run reads captain and style back from the "选择队友" screen, and taking over mid-run identifies the day through the calendar.
- Tapping Start opens a start guide window that switches between "选择队友 → 选择笔记 → 选择器材" and closes automatically when the lineup is confirmed; it shows "正在识别…" while reading captain and style, and on the note/equipment steps clicking anywhere skips the guide so it never blocks you.
- The "准备与扭蛋" card adds a "训练剧本" dropdown (雪原越冬 / 东部大师, default 雪原越冬, locked while running and applied on the next start).
- Preparation page "自动选择 / 半自动" becomes a "懒鬼模式" switch (off by default: pick notes and equipment yourself, push forward after a short delay; on = automatic), and "刷到目标分" is renamed "连续刷至".

## v0.3.21

- Fixed the PT activity points settlement page getting stuck: it now has dedicated handling that advances to the final result automatically.
- Fixed the winter "周六加训" page being tapped before its button is drawn (wasting the day): the script now waits for the banner and the entry button to appear.

## v0.3.20

- A finished training run no longer enters the squad/lineup editor; it taps "前往主界面" and returns to the lobby directly.
- Event option pages now detect the two yellow cards at fixed positions and pick by priority (skill > stamina > attribute), deferring when the stamina gap is too small; when a card name or effect cannot be read it waits a tick instead of tapping blindly.
- Gacha adds 苦荞茶, 以麻深煎茶, 以麻深煎茶+ and 苦荞训练: cards that lower the stamina cap are only bought on Friday of week 6 (when warming up may work), enhanced versions cancel the penalty, and 以麻深煎茶+ is worth far more than other cards so it wins within its rarity.
- Shop catalog adds 赤心巧克力 (stamina +120) and the new 周游长草 (stamina cap 130).
- Character name matching is now exact-alias only, fixing wrong captains caused by single-character OCR misreads (近/述/玖/琥).
- The semi-automatic preparation confirm delay is now 2 seconds.

## v0.3.19

- Fixed game windows missing from the device list on some PCs with "未选择游戏窗口" on start: a stuck Android device scan no longer blocks the whole device refresh.
- Renamed the "试炼赛" button to "满星通关" (same behavior: enter a stage manually first, then start; stops automatically back on the activity map at full stars).
- Winter shop adds 苦荞茶 (this run's stamina cap -10 for a random attribute boost): only bought when stamina cap is above 130 or from week 7 onward, avoiding negative value.
- Installed builds no longer write six-stat panel debug crops to disk (which could pile up into gigabytes), and starting right on the "训练开始" transition now continues in place instead of tapping Back repeatedly.

## v0.3.18

- Fixed Trial matches getting stuck on the victory banner or tapping "restart match" after tapping Skip: transition frames wait during the confirm window, and the victory banner's own Skip is tapped as soon as it appears.
- Fixed buying the wrong card on the extra-gacha page ("带来额外的扭蛋收益！"): it now follows street gacha quality and stamina-recovery rules instead of treating rainbow cards as blue or buying stamina recovery at full stamina.

## v0.3.17

- Winter outing adds building-material pre-selection: when warm enough (cold/warm) the current style's building is chosen first; when too cold, a building that can be upgraded now is chosen first, and a wrong card is corrected automatically.
- Semi-automatic preparation now waits 1 second after all slots are filled before tapping Next, leaving time to change selections; automatic mode and MCP are unaffected.
- The two bottom-right main-screen buttons now use precise position detection, so shop panels and the winter outing home no longer get mistaken for the rest-room transition.
- Fixed MuMu emulator start failing with Capture failed; the first launch now shows a usage guide, reopenable from About.
- Fixed the winter subject page recording the previous subject's data when the first tag tap is swallowed by the game.
- Fixed detail-title verification failing when a shop item name fragment lacks the "+" suffix; added 拉丝昆布汁 to the codex.
- Fixed the captain page misreading 洺瑶 as 洛瑶 and failing to find the captain.
- Upgraded ok-script to 3.0.35 for more stable capture and runtime.

## v0.3.16

- 白神特制饮料 now uses its actual 65-point stamina recovery after the character bonus; the shop adds 烤甘薯 (raises this run's stamina cap by 10), prioritized over style-exclusive attribute items.
- Shop-style Friday post-training training now needs only 25 stamina (rest below 25); the 50-point threshold on other days stays unchanged.
- Fixed missing one tier when same-name specially blended drinks appear on the same shop screen: same-frame cards are no longer merged by name, and cards priced above their catalog tier confirm via details with the result cached for the visit.
- Fixed attribute items missed when a regular-customer bubble covers the card price: the right-side purchase bar price is used, occluded shelves wait for the next tick, and the same partial card is confirmed at most twice.

## v0.3.15

- Winter subject selection: during weeks 1–5 in extreme/severe cold, highest-level building material weights are balanced; from week 6 the current style's building is prioritized again.
- Winter shop catalog adds "白神的训练手册", "白神特制饮料", "白神的笔记" and "超·白神的馈赠"; 招牌三明治 and 自选三明治 are separated again, and 牧场牛奶's stamina gate now uses its actual 60-point recovery.
- The winter shop now confirms items via the right-side detail panel, matches truncated names to full codex titles, and checks the stamina gap for 0-coin stamina items as well; entering aligns to the first item and next-page swipes happen once.
- Fixed restock transition frames skipping items and first-time title mismatches being treated as sold out: it retries on the next tick and only skips after consecutive mismatches, so free supply boxes and 白神的馈赠 are not missed.
- Fixed stale frozen toasts making items get skipped; a first title mismatch now retries before deciding frozen or sold out.
- On the last warming day before a blizzard (Friday of weeks 1/3/5), subject selection prioritizes subjects that can upgrade the current building; added the "温暖" temperature tier.
- Fixed missed purchases when an event banner covers the shelf (e.g. 防守秘籍++) and when truncated names/prices skip detail confirmation (e.g. 白神的训练手册); the shopping list now filters frozen items so cold days don't take empty trips.
- Items are removed from the stale frozen skip list as soon as detail confirmation or pre-purchase title matching succeeds, so clickable items are no longer skipped.

## v0.3.14

- Added "白神的馈赠" (free +50 allowance) to the winter shop catalog, so it no longer pauses waiting for recognition.
- When the shop sees an unknown item name (for example, a restock animation covering the name), it now waits briefly and re-reads for up to 8 ticks instead of stalling.

## v0.3.13

- Adapted to the winter lakeside-trail screen: walk/row/picnic are now shown as 后山鹿道/雾湖泛舟/雪见便当 while keeping the same decision rules; the page is no longer mistaken for the shop and looped.
- Fixed the shop overlay being misread because of "出行" in the background; harvest-restock badges and effects that cover item names now wait for the banner to clear, instead of tapping cards and stalling.
- The shop now leaves immediately when "零用钱不足" appears and skips further visits that day, instead of retrying purchases or tapping the buy bar by mistake.
- Fixed the yellow teammate icon (dining car) being missed on gold subject buttons, so its building is still detected when the button background changes color.
- From week 6, the shop no longer restricts blue-quality items for any style; white-quality items remain excluded.

## v0.3.12

- Adapted to the new "雪原越冬" season: the shop splits original/current prices, skips frozen items and scrolls through pages; weekends add new locations (林中小屋/湖边步道/渔港食堂/商业街) and canteen job options.
- Winter subject selection now scores weighted style building materials × attribute temperature net gain × people multiplier; fixed bonus digits sticking to caps, missed negatives and attribute-rank letter/digit merging.
- Shop rules updated: 0-coin items are buyable and prioritized for every style, style-exclusive items ignore card color, and stamina-recovery items/gacha cards require a stamina gap > 60.
- Winter codex adds the mystery supply box, blind-box sandwich, New Year lucky bag and custom sandwich; truncated long names, event-banner overlaps and flickering blue/purple rarity are now handled, and the shop no longer closes on an empty frame.
- Added the new character 岚山吟子 and enabled shop-style captain selection; dialog pages with Skip tap Skip first, and unknown pages no longer tap attribute/building numbers.
- Toasts now appear in the center of the window and training results stay until manually closed; upgraded ok-script 3.0.34 / pyappify 1.0.30 for more stable capture and logging.
- Added a manual recording tool that saves frames, notes, OCR and chosen actions per page and builds an HTML overview.

## v0.3.11

- Two-choice and three-choice events now detect long-choice bars by image shape, so numbered options or changed spacing no longer stall the event page; option text is still used for the choice rules.
- The shop keeps a whole-shelf shopping list from restock day and decides each day whether to visit based on money, stamina and training day; timed training buffs are skipped on match days and weekends.
- Shop parsing now handles 4/5/6-card layouts, sold-out items, 0-coin top-ups and same-name tiers; the training style buys confirmed attributes early with the Friday post-training stamina gate, and "寺调" is corrected to "特调".
- Base "怪味饮料" now records its 30 stamina recovery, so it is not bought at high stamina; stamina items with unknown recovery use a conservative 45 estimate.
- Subject selection no longer reuses the previous subject's manager/teammate count; the roster name 「洺瑶」 is corrected with alias normalization for OCR misreads.

## v0.3.10

- Fixed packaged-build detection: source runs checked out on a release tag are treated as dev builds again, so dev-only unknown-item detail screenshots keep working; installed builds are unchanged.

## v0.3.9

- Simulated stock trading now prefers the most expensive affordable card; teammates only break ties.
- Before the final day, the shop buys by style: training style takes exclusive items and textbooks, other styles take only cash/stamina items, and attribute items are saved for the last day to spend down the balance.
- Equipment manuals are buyable again, exclusive to the training style, and ranked last in the style-exclusive tier.
- Known shop items no longer open each detail page: only codex-unknown items are read and cached; dev builds save screenshots of unknown item details for manual catalog entry.

## v0.3.8

- Fixed OCR misreading "特调" as "持调" and missing the item in the codex.
- When the registered-player cap is reached, training stops with a notice instead of tapping Start repeatedly.
- The Monitor page's six attributes now also update in the match-day lounge.
- Extra allowance shops follow remaining-Saturday payback: buy during weeks 1–5, in week 6 only discounted or "enhanced" diagonal-badge cards, and not in week 7; blue "extra allowance" gacha cards are no longer blocked by the blue-card rule.
- On the last week-7 street trip, blue cards are allowed from the first card; gacha/minigame styles take only essential items from the Saturday shop and open up on Sunday.
- National Cup and Trial Match no longer stall on the victory-prediction page or repeated continue prompts.
- Shop banners are no longer mistaken for products; two more technique cards were added to the codex.

## v0.3.7

- Same features as v0.3.6; this build includes the catalog fixture used by the release checks (no runtime changes).

## v0.3.6

- The Monitor page now asks for a training style first: the captain dropdown lists only that style, and leaving the captain empty keeps using the captain the game restored.
- Preparation pages now have two modes (auto / semi-auto) plus a "buy player position" toggle; the removed preconfigured mode falls back to auto, and layouts migrate to v9.
- Gacha and shop classification now share one item catalog: training-only items, globally skipped items, target priority (notes > player position > allowance card > style-exclusive > quality), and unknown items are logged to the Monitor page.
- Walk-street buying follows the allowance: below 360 only target cards/allowance cards/style-exclusive cards are bought, discounts also allow blue cards after a gacha, and the 120 reserve is kept unless all target cards are collected.
- Turning off "buy player position" stops buying it, probing for it, and reserving 120 for it.
- The Monitor page logs each gacha decision, with every card's buy/skip reason; read/unclassified frames are only saved after the animation settles.
- Leaving the gacha page mid-animation no longer clicks the old cards; stamina-clearing cards are no longer mistaken for recovery cards.

## v0.3.5

- Adapted to upstream OCRv6 changes: OCR recognition has been substantially strengthened, greatly reducing misreads.
- Automatic training no longer supports a multi-captain queue: score farming applies to one captain, with a 10-round cap when "train until target score" is checked; old multi-captain/queue config keys are discarded.
- At high stamina, an over-limit or unreadable failure rate no longer forces a rest: training continues while post-training stamina stays above 50.
- The Monitor page is now split into two columns: preparation/events/current progress on the left, and "Recent training" on the right showing captain, score and time for the last 20 rounds, scrollable; layouts migrate v6→v7 automatically.
- The events card now has an "Enhancements" title and aligned card/button rows.

## v0.3.4

- The update-success notice is shown only once: later launches go straight to the Monitor page instead of opening About again.
- Fixed failure rate 0% being read as 9%, which made the script rest even at full stamina.
- Failure-rate cap default is back to 1% (it was raised to 20% while 0% was misread as 9%); existing configs keep their own value.
- Fixed the note-study page being mistaken for an event-choice page, where repeatedly tapping card names stopped the task.
- Teammate-name recognition now uses one OCR pass per subject instead of up to 20, making each subject probe about one second faster.

## v0.3.3

- The update-success notice is shown only once: the first launch after an update still opens About, later launches go straight to the Monitor page.
- Subject scoring now uses `preview main + secondary (equipment and crit included) × people multiplier + 22 (manager present)`; training and other styles use different people tables, values extrapolate beyond 6 people, and gold/color frames only decide candidate eligibility.
- Failure-rate cap defaults to 20% for new configs (or when the key is missing); existing configs are not overwritten.
- When no captain/style is available, startup shows a message and stops instead of going back to the training room to guess the captain from the calendar; only the daily auto-popup training-plan page still reads the captain.

## v0.3.2

- Semi-automatic training can now continue: after taking over a training run already in progress, finishing one round starts the next automatically when "train until target score" is checked; without it the run still stops after that round.
- Gold frames are located by their left/right border columns, so framed subjects such as ball handling are no longer missed.
- The first frame on a subject page now waits for the main gain badge to finish drawing, so shooting no longer reports a main gain of 0.

## v0.3.1

- Re-quantified the training subject weighting algorithm to better match actual gains.
- Subject scoring now uses `preview main + secondary (equipment included) × (1 + 0.18 × people + 0.25 × frame bonus) + 22 (manager present)`; preferred attributes are uniformly ×1.1, and the old +0.5 fallback is gone.
- Subject candidates are now "any one of teammate / gold frame / color frame"; the gold-frame check sits on the button edge so it no longer appears and disappears, and color/gold are checked before teammate icons.
- Preview gains: main gain no longer reads as 0, stamina main gain and +8 secondary gains are no longer lost; failure rate 0% no longer reads as 9%.
- Subject timeline follows the new formula, lists only the weights that actually applied, and moves the marker to the end of the row.
- Dice-roll event is handled as two pages (roll page / result page); target value and rolled number are no longer treated as fixed coordinates.
- Emergency two-choice and priced two-choice events now pick the first option instead of stalling.
- Fishing events no longer stall on the settlement page; the first card pick waits for the slide-in to settle.
- Favor-level popup clicks the "tap anywhere to continue" text instead of spamming background text and stopping the task.
- "Tap screen to continue" transitions retry per page and only count adjacent ticks, so long-separated popups no longer cause a false stop.
- Stuck takeover no longer taps the screen center, avoiding accidental selection of the second option.
- Closing the shop now targets the X ink center, and falls back to the measured position when X is unreadable.
- On Hyakumegami's Saturday extra-training page with no stamina, the script goes to the outing map instead of repeatedly tapping training; a run can also start without a specified captain and keep going until the target score.

## v0.3.0

- **Runtime foundation replaced**: ok-script 3.0.19 and PP-OCRv6. A clean reinstall is recommended; updating in place leaves old components behind.
- Monitor page rebuilt on the new UI kit: one Monitor page only, and startup returns to it.
- "Recent Actions" is now "Recent Events"; match flow no longer floods it (training score and player registration remain as separate events).
- Recognition failures no longer tap the screen center: the frame is saved, re-read once, and the task stops with a second snapshot if the target is still missing.
- OCR: failure-rate readings use a 3-way vote (0% no longer becomes 9%); training attribute increases, teammate names and equipment counts are read more reliably.
- New pages handled: divination, settlement reward popups, goal-reached/scoreboard transitions, and card story pages.
- "Tap screen to continue" prompts are clicked on the text itself, not the screen center.
- Shop: all-attribute items now rank after specific-attribute items, matching the gacha ordering.
- Subject-selection timeline shows the actual requirement bonus (×1.1 is marked only where it applies).

## v0.2.16

- Gacha style now buys "advance payment" cards from week 4 (was week 5)
- Shop card clicking follows left-to-right order instead of skipping around
- Trial Match victory animation now taps "Skip" and continues instead of stalling
- When the extra-weekend overlay appears late, the script no longer taps Training directly, so the day's outing is not lost
- Gacha: coin icons OCR'd as circled numbers no longer block purchases; recovery cards are no longer rejected across the board near the stamina cap (basic recovery counted in full, enhanced at half)
- Week 7 Sunday shop now buys blue stat items; gacha result pages are no longer mistaken for card-select pages, so buyable gold cards are not lost

## v0.2.15

- Drinking a focus potion no longer triggers an extra tap on the screen center (no stray item popup)
- Monitor page National Cup button returns to "Start" immediately after stopping; repeated clicks while starting no longer queue a second start
- Weekends no longer stockpile stamina for the week-3 seaside camp: work-vs-park follows the stamina gap like any other weekend, and urgent restaurant jobs (double pay) are no longer dropped

## v0.2.14

- Talent "Favorite Draw": the shop choice is now automatic — highest quality first, then the most expensive affordable card; drops one tier when the pick does not go through
- Monitor page National Cup / Trial Match buttons now show "Stop" while the task is active and stop only that task
- Final Saturday: after buying one street card, lower-quality cards are allowed too

## v0.2.13

- Upgrading now replaces the old shop card on the monitor page with the events card (auto screenshot / national cup / trial match)

## v0.2.12

- Support for the new SSR character
- Story-page tap no longer lands on the training button, so extra outings are not skipped
- Fixed stray shop/gacha purchases: gacha style no longer buys regular items in the first week; allowance cards are also bought in probe mode (still keeping 120 in reserve)
- Restaurant no longer counts three teammates as two, so Play GM is picked when it should be
- Gacha: try the reroll button first when nothing is worth buying
- Faster subject selection (one less recognition pass per subject)
- Divination wait extended from 1.5 s to 2 s
- Six-stat caps are no longer lost when OCR splits the value box
- Quick match: chained event challenges and the event trial button
- Monitor button no longer stays pressed after clicking
- Fixed the captain-select page being mistaken for the multiplier page, which reverted the captain
- Weekly summary page is no longer misjudged as shop/gacha

## v0.2.11

- Subject selection no longer skips gold-bordered subjects when their teammate icon is missed

## v0.2.10

- Training multiplier records: a new best above 500% is recorded; the monitor page adds an "auto screenshot" switch (off = numbers only)
- Breath-holding difficulty picks a stamina-affordable tier and drops one tier when confirming does not advance
- Shop and gacha rules follow the item classification: training-only success charms, bitter/odd drinks by stamina gap, allowance cards prioritized for all styles, advance payment available from week 5
- Stars on the equipment page are no longer treated as empty slots
- Gacha/minigame styles no longer buy non-essential shop items in the first 6 weeks

## v0.2.9

- Captain and training-style dropdowns are now separate: selecting a captain fills in that captain's style, and the style can be changed on its own at any time (takes effect immediately)
- Unchecking the captain resets the style to "not selected"; a handover run with no captain and no style identifies the captain from the calendar once
- Existing saves get their style filled in from the current captain automatically

## v0.2.8

- Fixed the National Cup build failure: its match handler order is now shared with Quick Match instead of duplicated

## v0.2.7

- Captain filter: the rarity/position checkboxes click reliably now, and the selected captain is recognized right after filtering
- Quick Match: event stages run automatically, retry after a failed stage, and continue when all stars are earned
- National tournament: automatic challenge can be started directly from the monitor page

## v0.2.6

- Training preparation now has three modes: auto select, semi-auto, and preconfigured
- Each run's training result is recorded immediately and summarized when the task stops
- A shop item is no longer discarded when its price is misread as 0

## v0.2.5

- Training subjects without a teammate icon are no longer selectable (including the currently selected one)
- The training score page pauses for 1 second and its final value is used for judging (the register page no longer overrides it)
- Equipment event: an "attribute cap" option is picked first when present; otherwise stamina vs money is chosen by stamina ratio (below half takes stamina, otherwise money)
- Weekend extra-training page: after backing out of the subject page it goes out instead of looping back into training
- Training-camp event: the two bottom cards use the generic event rules (pure stamina recovery is skipped) instead of clicking the narration and getting stuck

## v0.2.1

- Closing the window no longer freezes: OpenVINO telemetry is turned off at startup
- In the training style, the last week's Saturday first visits the arcade for colored cards when there is enough money, and works only if nothing is bought

## v0.2.0

- On a Thursday with low stamina the rest is kept, so Friday's trip is not lost (gacha style)
- Training days no longer rest based on stamina alone: the subject page is opened first, and you back out if it does not fit
- The construction site no longer gets stuck when there is no steel: the "not enough building materials" dialog is recognized and closed
- Saturday extra training with a colored frame is recognized now; when the day has no rest button, the bot trains if stamina allows and goes out otherwise
- "Focus" and "Stamina" are separated, and the focus recovery switch has its real name back
- A random event with two choices no longer stops on the dialog without choosing
- After shopping, 120 pocket money is kept for the two target colored cards at the arcade; colored gacha in the card pool is bought too
- On an outing day the arcade is checked first for the "note inheritance / player position" colored cards
- When "Rowing race!" appears in the park it is chosen first; on the last week's Saturday the park is used only when there is a rowing race, otherwise the bot works
- Choosing the "awareness" subject no longer clicks twice
- Post-training stamina is read from the pill numbers only, taking the smaller of "current / after training", so a stamina increase is not undercounted
- On the fourth week's Wednesday the subject is chosen by post-training stamina, keeping Thursday's session

## v0.1.20

- The "captain" controls in the installed build are no longer all grayed out
- Six-attribute surge cards are not bought before week 7
- When the urgent-hire queue does not get the urgent-hire card, the plan is restored instead of working empty-handed
- Map decisions are recorded per day, so the last outing is not squeezed out by an urgent hire

## v0.1.19

- R-rarity captains now have their style and position recognized when choosing a captain
- The low-focus dialog is handled before the page underneath, so the equipment page no longer loops forever
- Team scores read all 5 positions even when OCR joins the text
- The breath-hold difficulty page is recognized on its own; a card choice skipped by a pause is retried on the next tick
- The rest threshold follows the version and no longer needs to be adjusted in the UI
- With an arcade discount, the gacha style decides by the discounted threshold
- The weekend picnic is decided by the stamina shortfall, and the old setting is dropped
- Page recognition covers 17 more pages; the regression set went from 45.9% to 95.9%

## v0.1.18

- The About page now lists the real changes instead of only the sync tag and version
- The page classification now covers the restaurant, arcade, park, shop and story pages
- Selecting a captain filters by rarity and position first, so you no longer page through all sixteen cards
- The captain filter keeps only the captain's own rarity tier
- The captain filter checkbox is now toggled by clicking its square, not its text label
- Week 7 Saturday goes straight out; Sunday only enters the shop to spend the pocket money
- The weekend work threshold is back to 360
- After the half-price gacha week the weekend work threshold drops to 200
- Same-quality gacha now prefers two recommended attributes instead of being taken by a single jump stat
- The divination result page for Terumi Hinata can now be confirmed properly

## v0.1.17

- The training-day main screen is no longer mistaken for the captain page, so it no longer reports a missing captain
- A new round no longer instantly reports an unreadable captain, and the focus fallback no longer floods the log
- The construction site page can build normally, and event dialogue is no longer taken for a location page
- Event dialogue mentioning the park is no longer taken for the weekend map
- Skipped clicks during a pause no longer count as a click, so waiting time is no longer judged as stuck
- Event point settlement is no longer taken for the player registration page
- The player registration page no longer clicks "Next" for nothing
- A taken-over training session records the captain's name, and an unreadable failure rate no longer trains blindly
- Training no longer falsely reports a failure, and the game can return to the title screen by itself

## v0.1.16

- The bot no longer steals the mouse while you are using the keyboard or mouse

## v0.1.15

- The announcement page at game start can now be closed properly
- Shop purchase order refined: equipment guides and manuals first, attribute drinks after the wanted attributes
- On the third week's weekend the stamina is pulled back above one hundred, and the last day by the sea is no longer a rest day
- The attribute goods in the shop are bought out before the last match
- Release fix: sync the update repository right after pushing the tag

## v0.1.14

- An attribute that is nearly full is no longer trained blindly; the shortfall is filled by position needs
- The restaurant's weekend urgent hire is handled first; when stamina is short the original plan is kept

## v0.1.13

- The weekend no longer follows a fixed schedule: the training style goes to the park, to work or to spend depending on the stamina shortfall
- The training style no longer visits the arcade or the game centre on weekends: it works when stamina allows and saves the money for the shop's milk
- Shop purchases are unified into one priority: cash, milk, stamina, textbooks, equipment, attributes
- The release notes now list this update automatically instead of only showing the install template
- An unregistered item in the shop is kept as a sample and is no longer placed before the registered items
- Roster collection no longer drags nothing or misses rows: reaching the top and bottom is judged by the actual movement
- The shop now recognizes goods by their base name, opens the details to see the effect, and by default does not buy the blue and white ones
- The monitor page can reach the target score without choosing a captain, and continues with the calendar captain after taking over
- The monitor page layout notes are completed and the five missing keys are written back
- When the fishing spot's confirm button does not react, the cheaper option is chosen instead
- The gold frame is no longer missed when a colored frame is shown at the same time
- Training no longer falsely reports a failure when it finishes

## v0.1.11

- The shop now buys "Jackpot" too, which always pays out pocket money
- The installer moved to its own cnb repository, so the next installer no longer grows with it

## v0.1.10

- When both weekend location switches are off, the stamina shortfall decides between the park and the restaurant
- Screenshots now work on Windows 10
- With 360 pocket money the bot goes to the arcade, and works when there is not enough
- The installer is exported to cnb after a release, so domestic downloads do not wait for GitHub

## v0.1.9

- Added a "save debug evidence" switch, off by default in the installed build
- The announcement page at game start no longer blocks the task
- The first run needs the game opened manually once
- Added a "Stop" button to the monitor page: it only stops the training task, not the executor or the queue
- The quick match switch no longer starts the script as a side effect
- The China build no longer connects to GitHub for install and update: it uses the cnb.cool domestic update source
- The application icon was replaced, which also fixed the screenshot tool
