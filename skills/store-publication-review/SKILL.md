---
name: store-publication-review
description: Use this when reviewing an app or software project before publishing it to the App Store or Google Play. It reviews technical requirements, privacy, accounts, AI, metadata, and a blockers report.
metadata:
  author: Juan Camilo Villada @JuanCamCVillada
  version: "1.0.0"
---

# Publication Review (App Store and Google Play)

Objective: review a project before submitting it for review and deliver a report detailing what blocks publication, what poses a rejection risk, and what is already good, along with the specific fix for each item (file, line, text, or console step).

Report tone: narrative, well-explained, and objective. In the user's language.

## 1. Minimum context before starting

If not clear from the conversation, ask in a single batch (AskUserQuestion if available):
- Target stores: Google Play, App Store, or both.
- Where the code is located (repo, connected folder, or attached files).
- Play Console account type: personal (created after Nov 13, 2023) or organization.
- Sensitive category: finance, health, kids, gambling, dating, generative AI, VPN.
- Whether it has login, payments/subscriptions, ads, or external AI.

If the user does not respond, assume both stores and a personal account, and state this at the beginning of the report.

## 2. Verify current requirements (mandatory)

Rules change every year. Before judging, search the web and confirm with official sources:
- Current target API level required by Google Play for new apps and updates (support.google.com/googleplay/android-developer, target API level article).
- Minimum Xcode/iOS SDK version required by App Store Connect (developer.apple.com/news and /app-store/submitting).
- Recent changes to App Review Guidelines (developer.apple.com/app-store/review/guidelines) and Google Play Policies (Policy Center), especially privacy, AI, and account deletion.
- Closed testing requirement for new personal Play accounts (12 testers / 14 days as of the creation date of this skill; confirm).

Note the date and source of each requirement used in the report.

## 3. Detect the stack and locate key files

- Flutter: `pubspec.yaml`, `android/app/build.gradle(.kts)`, `android/app/src/main/AndroidManifest.xml`, `ios/Runner/Info.plist`, `ios/Runner/PrivacyInfo.xcprivacy`, `ios/Podfile`.
- React Native / Expo: `package.json`, `app.json`/`app.config.*`, `eas.json`, `android/` and `ios/` folders.
- Native Android: `build.gradle`, `AndroidManifest.xml`. Native iOS: `.xcodeproj`, `Info.plist`, `PrivacyInfo.xcprivacy`.
- Associated backend (Supabase, Firebase, custom API): security rules, account deletion endpoints.

Read the code; do not assume. Use grep to search for SDKs, permissions, keys, and calls to AI providers.

## 4. Review checklist

Classify each item as BLOCKER (cannot be submitted or near-certain rejection), RISK (probable rejection or review issue), or OK.

### A. Technical
- targetSdkVersion / compileSdk meets Play's current minimum.
- iOS build uses the required Xcode/SDK version.
- Delivery format: AAB for Play; release signing configured (no debug keystore).
- versionCode / versionName and CFBundleVersion / CFBundleShortVersionString incremented.
- No debug logs, debug banners, staging endpoints, or development flags in release.
- Icons and splash screens in all resolutions; correct app name.
- If the app depends on a backend, it is stable and in production.

### B. Code security
- No secrets in the repo or binary (private API keys, Supabase service_role, OpenAI/Anthropic keys, tokens). LLM calls must go through a backend.
- HTTPS everywhere; no `usesCleartextTraffic=true` or broad ATS exceptions (`NSAllowsArbitraryLoads`).
- Database rules (Supabase RLS, Firestore rules) do not leave data exposed.
- Obfuscation/minification in Android release (R8) if applicable.
- Dependencies free of severe known vulnerabilities (check `flutter pub outdated`, `npm audit`, or equivalent).

### C. Privacy and data
- Privacy policy published at a public URL and also accessible from within the app.
- Inventory of third-party SDKs (analytics, ads, crash reporting, auth, payments) and what data each one collects.
- This inventory matches what is declared in Data Safety (Play), App Privacy (Apple), and the privacy policy. Contradictions between these three sources are the most frequent cause of rejection.
- iOS: `PrivacyInfo.xcprivacy` present and consistent; third-party SDKs have their privacy manifests; use of "required reason APIs" declared.
- Permissions: only those necessary. Each iOS permission has a clear, specific `NS...UsageDescription` text. On Android, review sensitive permissions (background location, SMS, contacts, QUERY_ALL_PACKAGES, all files access) that require a special declaration.
- Tracking: if using IDFA or cross-app tracking, App Tracking Transparency is implemented.

### D. User accounts
- If registration exists: option to delete the account from within the app (Apple and Google) plus a web deletion link (Google).
- Deletion actually removes data on the backend (or explains what is retained and why).
- If offering third-party social login on iOS, check whether the requirement to offer Sign in with Apple or an equivalent option applies.
- Functional demo account or demo mode for the reviewer, with instructions in the review notes.

### E. AI (if the app uses external models)
- Notice and consent before sending personal data to the provider, indicating which provider and what data.
- Generated content policy: moderation or filters, mechanism to report offensive content (Google requires this for generative AI apps).
- Do not present AI responses as professional advice (financial, medical, legal) without a disclaimer.

### F. Payments and monetization
- Digital content or features sold via each store's in-app purchases (Apple 3.1, Play Billing), unless verified current exceptions apply.
- Subscriptions: price, period, renewal, and how to cancel visible before paying; link to terms.
- "Restore purchases" button on iOS.
- Ads: non-intrusive, not on lock screens or mimicking the UI; declared in console.

### G. Content and metadata
- Honest age rating (IARC questionnaires in Play and App Store Connect).
- Original name, icon, and screenshots: no third-party trademarks, logos, or names (Apple 4.1, Play impersonation policies).
- Screenshots show the real app, without promising features that do not exist.
- Support, marketing, privacy, and terms URLs working.
- The app has sufficient functionality: it is not just a WebView of a website or a template (Apple 4.2 and 4.3).

### H. Sensitive categories
- Finance: financial features declaration in Play; if handling real money, licenses or disclosures by country.
- Health: health apps declaration in Play; no unsupported medical claims.
- Kids: Families (Play) and Kids Category (Apple) requirements; no disallowed ads or analytics.

### I. Store process
- New personal Google Play account: closed testing (not internal) with enough testers for the required period; recommend 15–20 active testers who open the app multiple times, not just install it.
- Prepare answers for the production access form (what was tested, what was fixed based on feedback).
- Apple: fill out App Review Information completely; respond to rejections in Resolution Center citing the guideline.

## 5. Deliverable

A report with this structure:

1. **Summary**: store(s), stack, assumptions made, and verdict (Ready / Ready with risks / Not ready).
2. **Blockers**: each with what fails, where (file and line or console screen), why it gets rejected (guideline or policy), and how to fix it, with the exact code or text when applicable.
3. **Risks**: same format.
4. **OK**: brief list of what was verified.
5. **Console steps**: what the user must do manually in Play Console and App Store Connect (forms, testers, demo account).
6. **Sources and date** of the verified requirements.

Format: if the report is short, put it in the response. If it is long or will be shared with a team or client, create it as a document.

If the user requests it, apply the code fixes directly in the project, one by one, and re-run the checklist on what was changed.

## Rules

- Never upload, submit, or publish anything in the consoles without user confirmation.
- Do not invent requirements: if you could not verify one, mark it as "to be confirmed".
- Use the text labels BLOCKER / RISK / OK in the report.