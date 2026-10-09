# RiskGate kurulum rehberi (Türkçe)

Bu rehber, bu depoyu GitLab Transcend hackathon sandbox'ında çalışan bir demoya ve eksiksiz bir Devpost başvurusuna dönüştürmek için gereken her adımı sırasıyla anlatır. İngilizce kısa sürümü: [SETUP.md](SETUP.md).

GitLab arayüzündeki menü ve buton adları İngilizce olduğu için **kalın** ve İngilizce yazıldı.

**Kritik tarihler (Türkiye saati UTC+3):**

| Ne | Ne zaman |
|---|---|
| Son teslim | **27 Ekim 2026, 16:00** (13:00 UTC) |
| Discord ofis saati 1 | 15 Ekim 2026, 22:00 (19:00 UTC) |
| Discord ofis saati 2 | 20 Ekim 2026, 13:00 (10:00 UTC) |
| Jüri değerlendirmesi | 28 Ekim – 14 Kasım 2026 |
| Sonuçlar | yaklaşık 16 Kasım 2026 |

Videoyu en geç **25 Ekim**'de YouTube'a yükleyin, çünkü işlenmesi saatler sürebilir.

---

## 0. Hazırlık: gerekenler

- GitLab.com hesabı ve Devpost hesabı.
- Windows için **Git for Windows**. Git Credential Manager onunla birlikte gelir.
- **Python 3.12** ve **uv** (<https://docs.astral.sh/uv/>). Yerel testler ve flow dışa aktarma için gerekir.
- **Docker Desktop**, yalnızca Google Cloud kurulumu için. `gcloud` ve OpenTofu konteynerde çalıştığı için ayrıca kurmanız gerekmez.
- Google Cloud için bir Google hesabı ve kart doğrulaması. İsteğe bağlıdır ama jüride +0,2 bonus puan getirir.

Yerel kontrol (isteğe bağlı ama önerilir):

```powershell
cd "C:\Users\Seyit Kaan\Desktop\riskgate"
uv sync --all-extras
uv run pytest
```

---

## 1. GitLab'e giriş ve hackathon onboarding'i

1. Devpost'ta hackathon'a kaydolun: <https://gitlab-transcend.devpost.com/> > **Join hackathon**.
2. <https://contributors.gitlab.com/transcend-hackathon> adresini açın ve GitLab hesabınızla giriş yapın (**Sign in**).
3. Transcend kartındaki **Get started** düğmesine tıklayın, **Devpost kullanıcı adınızı** yazıp gönderin. Her GitLab kullanıcısı ve her Devpost adı yalnızca bir kez kaydolabilir.
4. Onayı bekleyin. Yaklaşık 24 iş saati sürer. Onaydan sonra şunlar oluşur:
   - Herkese açık proje: `https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/<SAYISAL_KULLANICI_ID>/showcase`
   - Size atanmış bir onboarding issue'su: `.../showcase/-/work_items/1` ("Welcome to the Transcend Hackathon").
   - Alt grubunuzda **Developer** rolü ve özel **"Developer + AI"** rolü. Maintainer rolü verilmez, bu yüzden bazı proje ayarları 403 hatası verir.
5. **Projeyi mutlaka bu showcase projesinde geliştirin.** Kişisel namespace'te Duo Agent Platform yoktur. Jürilerden Dennis Meister da katılımcılara showcase projesini kullanmalarını söyledi.
6. İki numarayı not edin:
   - **Sayısal kullanıcı ID'si:** profil sayfanızda (avatar > adınız) "User ID" olarak yazar. Proje yolundaki sayıyla aynıdır.
   - **Proje ID'si:** showcase projesinin ana sayfasında sağ üstteki **⋮** menüsü > **Copy project ID**.

Destek kanalları:
- GitLab Discord'daki **#transcend-hackathon** kanalı: <https://discord.gg/gitlab>
- Onboarding issue'nuzda `@gitlab-org/developer-relations/contributor-success` grubunu etiketleyerek soru sorabilirsiniz. Ekip genellikle bir gün içinde yanıt veriyor.

---

## 2. Personal Access Token (PAT) oluşturma

Neden gerekli: sandbox'ta project access token veya servis hesabı verilmiyor. Flow'un kendi token'ı da GitLab kaynak kodu gereği MR birleştiremiyor (merge), onaylayamıyor ve release oluşturamıyor. Bu yüzden RiskGate'in CI işleri MR notunu, etiketleri, auto-merge'ü, incident'ı ve Flows API çağrısını **sizin token'ınızla** yapar. Bu işlemler GitLab'de sizin adınızla görünür. README'nin "Honest limits" bölümü bunu açıkça belirtiyor.

1. Avatar > **Edit profile** > sol menüde **Access tokens** (bazı sürümlerde **Personal access tokens**) > **Add new token**.
2. Alanları doldurun:
   - **Token name:** `riskgate-ci`
   - **Expiration date:** `2026-11-19`. Jüri süreci 14 Kasım'da bitiyor ve sonuçlar 16 Kasım civarında açıklanıyor. Token bu süre boyunca geçerli kalmalı ve **20 Kasım'dan önce** sona ermeli.
   - **Scopes:** yalnızca **`api`**.
   - Ekranda hem "fine-grained" hem "legacy" seçeneği varsa **legacy** token seçin. Fine-grained izinlerin Flows API ile çalıştığı doğrulanmadı.
3. **Create token** düğmesine basın. Token **yalnızca bir kez** gösterilir: kopyalayıp parola yöneticinize kaydedin.
4. Token'ı hiçbir dosyaya yazmayın, commit etmeyin ve video kaydında göstermeyin.

---

## 3. Bu depoyu showcase projesine gönderme

1. `.riskgate/config.yml` dosyasında `gitlab.project_path` değerini doldurun:

   ```yaml
   gitlab:
     url: https://gitlab.com
     project_path: gitlab-ai-hackathon/transcend-october-2026/<SAYISAL_KULLANICI_ID>/showcase
   ```

2. Değişikliği commit edin:

   ```powershell
   cd "C:\Users\Seyit Kaan\Desktop\riskgate"
   git add .riskgate/config.yml
   git commit -m "Set the GitLab project path"
   ```

3. Showcase projesini remote olarak ekleyip gönderin:

   ```powershell
   git remote add showcase https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/<SAYISAL_KULLANICI_ID>/showcase.git
   git ls-remote --symref showcase HEAD     # beklenen çıktı: ref: refs/heads/main
   git fetch showcase
   git branch -M main
   git merge showcase/main --allow-unrelated-histories -X ours -m "Merge the provisioned showcase history"
   git push showcase main
   ```

   Açıklamalar:
   - Varsayılan dal **`main`**. `ls-remote` başka bir dal gösterirse durun ve onboarding issue'nuzda sorun.
   - Showcase projesi bir README commit'iyle başlatıldı ve force-push kapalı. Bu yüzden onun geçmişini üzerine yazamazsınız, **birleştirirsiniz**. `-X ours` seçeneği, çakışmada bu deponun README'sini tutar.
   - Kimlik doğrulama: Git Credential Manager bir tarayıcı penceresi açar, GitLab ile giriş yaparsınız. Alternatif olarak kullanıcı adınızı ve `write_repository` yetkili ayrı bir token kullanabilirsiniz. CI için oluşturduğunuz PAT'ı burada kullanmayın.
4. Kontrol edin:
   - Proje ana sayfasının sağ tarafında **MIT License** görünmeli. Bu, hackathon'un zorunlu şartlarından biri.
   - **Build > Pipelines** sayfasında `main` için ilk pipeline başlamalı. Değişkenler henüz tanımlı olmadığı için GitLab'e yazan adımlar uyarıyla atlanır. Bu normaldir.

---

## 4. Etiketleri oluşturma

**Manage > Labels > New label** ile aşağıdaki etiketleri tek tek oluşturun. Renk fark etmez.

| Etiket | Ne için |
|---|---|
| `riskgate` | Delivery flow'un işleyeceği issue'lar. Bu etiket önceden var olmalı, çünkü `/label ~riskgate` quick action'ı yalnızca var olan etiketleri ekler. |
| `riskgate::hands-off` | Gate kararı: insan yok |
| `riskgate::supervised` | Gate kararı: üretimden önce insan onayı |
| `riskgate::assisted` | Gate kararı: birleştirmeden önce insan incelemesi |
| `riskgate::blocked` | Plan reddedildi |
| `riskgate-revert` | Incident flow'un açtığı geri alma (revert) MR'ları |
| `riskgate-incident` | Incident issue'ları |

`::` içeren etiketler "scoped" etikettir. Bir MR'da aynı kapsamdan yalnızca biri bulunabilir.

---

## 5. CI/CD değişkenleri

Yol: **Settings > CI/CD** > **Variables** bölümü (kapalıysa **Expand**) > **Add variable**.

Form alanlarını şöyle doldurun:
- **Type:** Variable
- **Environments:** All (varsayılan)
- **Visibility:** aşağıdaki tabloya göre
- **Flags > Protect variable:** **KAPALI** (bütün RiskGate değişkenleri için)
- **Flags > Expand variable reference:** **KAPALI**
- **Description:** isteğe bağlı
- **Key** ve **Value:** tablodaki gibi

| Key | Value | Visibility | Protect | Ne zaman |
|---|---|---|---|---|
| `RISKGATE_GITLAB_TOKEN` | 2. adımdaki PAT | **Masked and hidden** | **Kapalı** | Şimdi |
| `RISKGATE_INCIDENT_FLOW_CONSUMER_ID` | 6.5. adımdaki sayı | Visible | Kapalı | Incident flow etkinleştirildikten sonra |
| `RISKGATE_GCP_ENABLED` | `true` | Visible | Kapalı | Google Cloud kurulumundan sonra (8. adım) |
| `RISKGATE_CHAOS_CANARY_FAULT_RATE` | `0.5` | Visible | Kapalı | **Yalnızca** demo issue D sırasında. Rollback başlar başlamaz silin. |
| `RISKGATE_AGENT_MONITOR` | `on_failure` veya `always` | Visible | Kapalı | İsteğe bağlı: dağıtım sonrası Duo CLI sağlık incelemesi (kredi harcar) |
| `RISKGATE_DRY_RUN` | `1` | Visible | Kapalı | İsteğe bağlı, yalnızca prova için: GitLab'e yazmaz, Google Cloud'u çağırmaz |

**`RISKGATE_GITLAB_TOKEN` neden "Protected" değil?** Korumalı (protected) değişkenler yalnızca korumalı dal ve etiketlerdeki pipeline'lara verilir. Risk gate ise MR pipeline'larında, yani korumasız feature dallarında çalışır. Token korumalı olsaydı gate onu göremez, rapor notu, etiket ve auto-merge adımlarını atlardı. Bu yüzden token **Masked and hidden** olmalı ama **Protected olmamalı**. Bu tercihin riskleri [SECURITY.md](../SECURITY.md) dosyasında (T3) anlatılıyor.

**"Masked and hidden" ne yapar?** Değer job loglarında `[MASKED]` olarak görünür ve arayüzde bir daha gösterilmez. Değiştirmek için değişkeni silip yeniden eklemeniz gerekir.

Ek notlar:
- Bu sayfada 403 hatası alırsanız (bir katılımcı bildirdi), hata metnini onboarding issue'nuza yazın.
- İsteğe bağlı: onboarding issue'nuzda "Pipelines must succeed" ayarının açılmasını isteyin. Ekip bunu başka bir katılımcı için açtı.

---

## 6. Flow'ları oluşturma ve tetikleyicilerle etkinleştirme

**Ön koşul:** `.gitlab/duo/agent-config.yml` dosyası `main` dalında olmalı. 3. adımda gönderildi. GitLab bu dosyayı **yalnızca varsayılan daldan** okur. Bir MR'daki değişiklik, birleştirilene kadar etkisizdir.

### 6.1 Flow tanımını hazırlama

```powershell
cd "C:\Users\Seyit Kaan\Desktop\riskgate"
uv run python scripts/duo/validate_flows.py
uv run python scripts/duo/export_flow.py flows/riskgate-delivery.yml | Set-Clipboard
```

İlk komut iki flow'u GitLab'in flow şemasına ve RiskGate'in kurallarına göre denetler. İkinci komut, arayüze yapıştırılacak çıplak `definition` YAML'ını panoya kopyalar.

### 6.2 Delivery flow'u oluşturma

1. Projede sol menüden **AI > Flows** > **New flow**. Bazı sayfalarda bu menü **Automate** adıyla geçer.
2. Alanları doldurun:
   - **Display name:** `flows/riskgate-delivery.yml` içindeki `name`
   - **Description:** aynı dosyadaki `description`
   - **Visibility:** **Public**
3. YAML (configuration) alanına panodaki tanımı yapıştırın ve kaydedin (**Create flow**).
4. Hata alırsanız: mesaj GitLab'in flow doğrulayıcısından gelir. `validate_flows.py` çıktısıyla karşılaştırın. Çözemezseniz hata metnini olduğu gibi onboarding issue'nuza yazın, ekip bunu istiyor.

### 6.3 Delivery flow'u etkinleştirme ve tetikleyiciler

1. **AI > Flows** > **Managed** sekmesi > "RiskGate Delivery" (verdiğiniz ad) > **Enable**.
2. Proje olarak showcase projenizi seçin.
3. **Add triggers** ile iki tetikleyici ekleyin:
   - **Work item** > **Created**
   - **Mention**
4. **Enable** düğmesine basın. GitLab, adı `ai-<flow-adı>-gitlab-ai-hackathon` biçiminde olan bir **servis hesabı** oluşturur ve projeye Developer olarak ekler.
5. Servis hesabının tam adını **AI > Triggers** listesinde (Service account sütunu) görürsünüz. Not edin, mention için gerekecek.

### 6.4 Incident flow'u oluşturma ve etkinleştirme

6.1–6.3 adımlarını `flows/riskgate-incident.yml` için tekrarlayın:

```powershell
uv run python scripts/duo/export_flow.py flows/riskgate-incident.yml | Set-Clipboard
```

Tetikleyici olarak **yalnızca Mention** ekleyin. Otomatik başlatmayı CI, Flows REST API ile yapar.

### 6.5 Incident flow'un consumer ID'sini bulma

1. <https://gitlab.com/-/graphql-explorer> adresini açın (GitLab'e giriş yapmış olmalısınız).
2. Aşağıdaki sorguyu yapıştırın, `<PROJE_ID>` yerine 1. adımda kopyaladığınız proje ID'sini yazın ve çalıştırın:

   ```graphql
   query {
     aiCatalogConfiguredItems(projectId: "gid://gitlab/Project/<PROJE_ID>") {
       nodes { id item { name } }
     }
   }
   ```

3. Sonuçta adı incident flow olan satırın `id` değeri `gid://gitlab/AiCatalogItemConsumer/12345` gibi görünür. **Sondaki sayıyı** alın.
4. Bu sayıyı 5. adımdaki tabloya göre `RISKGATE_INCIDENT_FLOW_CONSUMER_ID` değişkeni olarak ekleyin.

### 6.6 Yedek plan: tetikleyici eklenemezse

Bir katılımcı bazı tetikleyici türlerini ekleyemediğini bildirdi. **Work item > Created** eklenemezse yalnızca **Mention** ile devam edin: issue'yu şablonla açın, ardından şu yorumu yazın:

```text
@ai-<flow-adı>-gitlab-ai-hackathon please deliver this issue
```

Delivery flow mention ile de başlar.

### 6.7 İlk çalıştırmayı nasıl tanırsınız

Issue açıldıktan sonra kısa süre içinde:
- Issue'da flow'un "has started" notu ve oturum bağlantısı görünür.
- **AI > Sessions** altında oturum listelenir.
- **Build > Pipelines** sayfasında `workload` adlı tek job'lu bir pipeline görünür (kaynak: `duo_workflow`).

Flow çalıştırmaları GitLab kredisi harcar. Ayrı bir deneme issue'su açmak yerine 10. adımdaki ilk demo issue'sunu test olarak kullanın.

---

## 7. Özel ajan (custom agent): RiskGate Explainer

1. **AI > Agents** > **New agent**.
2. Alanları doldurun:
   - **Display name:** `RiskGate Explainer`
   - **Description:** `agents/riskgate-explainer.yml` içindeki `description`
   - **Visibility:** **Public**
   - **System prompt:** dosyadaki `system_prompt` metninin tamamı
   - **Available tools:** dosyadaki `tools:` listesindeki her aracı açılır listeden seçin. İsimler birebir aynı olmalı.
3. **Create agent**, ardından ajan sayfasında **Enable** > bu proje.
4. Kullanım: bir MR'ı açın > GitLab Duo panelini açın > **New chat** (veya **Add new chat**) > ajan seçiciden **RiskGate Explainer** > örneğin şunu sorun: "Why did this MR get its autonomy level?"

---

## 8. Google Cloud kurulumu ($300 deneme kredisi)

Bu bölüm isteğe bağlıdır ama jüride **+0,2 bonus** getirir. Şartlar: dağıtım kodu herkese açık depoda olmalı ve canlı bağlantı jüri boyunca açık kalmalı.

### 8.1 Hesap

1. <https://cloud.google.com/free> > **Get started for free**.
2. Google hesabınızla giriş yapın, ülke olarak Türkiye'yi seçin ve kart doğrulamasını **kendiniz** tamamlayın. Yeni müşterilere 90 gün geçerli $300 kredi verilir.

### 8.2 Bootstrap'i çalıştırma

1. Docker Desktop'ı açın ve "Engine running" durumunu bekleyin. Bootstrap `google/cloud-sdk` imajının içinde çalışır ve OpenTofu'yu kendisi indirir. Yerelde `gcloud` veya `tofu` kurmanız gerekmez.
2. Hazır olsun:
   - GitLab **proje ID'si** (1. adım).
   - İstediğiniz **GCP proje ID'si**, örneğin `riskgate-<kısa-ad>`. 6–30 karakter olmalı, küçük harf, rakam ve tire içerebilir ve dünya genelinde benzersiz olmalı.
3. PowerShell'de, depo kökünde çalıştırın. GCP projesi henüz yoksa `--create-project` bayrağını ekleyin:

   ```powershell
   cd "C:\Users\Seyit Kaan\Desktop\riskgate"
   docker run --rm -it `
     -v "${PWD}:/workspace" -w /workspace `
     -v riskgate-gcloud:/root/.config/gcloud `
     -v riskgate-tools:/opt/riskgate `
     google/cloud-sdk:586.0.0-slim `
     bash scripts/gcp/bootstrap.sh --project <GCP_PROJE_ID> --gitlab-project-id <GITLAB_PROJE_ID> --create-project
   ```

   - Windows'ta `.\scripts\gcp\bootstrap.ps1` aynı komutu çalıştıran bir sarmalayıcıdır. Parametre adları için [infra/README.md](../infra/README.md) dosyasına bakın.
   - İmaj sürümü `scripts/gcp/bootstrap.sh` dosyasının başında sabitlenmiştir. Oradaki komut farklıysa onu kullanın.
   - `riskgate-gcloud` ve `riskgate-tools` adlı Docker volume'ları, Google girişini ve OpenTofu'yu çalıştırmalar arasında saklar.
4. Script sırasıyla şunları yapar:
   1. **Giriş:** bir URL yazdırır. URL'yi tarayıcıda açın, Google hesabınızla onaylayın ve verilen kodu terminale yapıştırın.
   2. **API'ler ve faturalandırma:** API'leri açar ve faturalandırmayı kontrol eder. Fatura hesabı bağlı değilse **çıkış kodu 3** ile durur ve bir konsol bağlantısı yazdırır (`https://console.cloud.google.com/billing/linkedaccount?project=...`). Bağlantıdan deneme fatura hesabını projeye bağlayın ve **aynı komutu aynı bayraklarla** yeniden çalıştırın.
   3. **State ve plan:** OpenTofu durumu için bir GCS bucket'ı oluşturur, [infra/terraform](../infra/README.md) planını gösterir ve uygulamadan önce onay ister.
   4. **Çıktı:** sonunda "Paste this over the gcp, services, urls and oidc sections of .riskgate/config.yml" başlığıyla bir YAML bloğu yazdırır.

Script idempotenttir, yani tekrar çalıştırmak güvenlidir. Her çalıştırmada aynı bayrakları verin.

### 8.3 Çıktıları yapılandırmaya yazma

Yazdırılan YAML bloğunu `.riskgate/config.yml` dosyasındaki `gcp`, `services`, `urls` ve `oidc` bölümlerinin **yerine** yapıştırın. `version` ve `gitlab` bölümleri olduğu gibi kalır. Blok şu biçimdedir:

```yaml
gcp:
  enabled: true
  project_id: "<GCP proje ID>"
  project_number: "<GCP proje numarası>"
  region: "us-central1"
  artifact_repo: "riskgate"
  wif_provider: "projects/<NUM>/locations/global/workloadIdentityPools/gitlab/providers/gitlab-com"
  deployer_service_account: "<deployer SA e-postası>"
services:
  staging: "..."
  production: "..."
  ops: "..."
urls:
  ledger_staging: "https://..."
  ledger_production: "https://..."
  ops: "https://..."
oidc:
  audience: "riskgate"
```

Ardından:

```powershell
git add .riskgate/config.yml
git commit -m "Configure Google Cloud"
git push showcase main
```

Not: bu dosya bir MR ile değiştirilseydi self-modification kuralı MR'ı `assisted` yapardı. Kurulum sırasında doğrudan `main`'e göndermek sorun değil.

### 8.4 Etkinleştirme ve kontrol

1. 5. adımdaki tabloya göre `RISKGATE_GCP_ENABLED` = `true` değişkenini ekleyin. Pipeline kuralları, hiçbir iş `config.yml` dosyasını okumadan önce değerlendirildiği için bu değişken ayrıca gereklidir.
2. **Bütçe uyarısı:** **Console > Billing > Budgets & alerts > Create budget**. Örneğin $10 tutar, %50, %90 ve %100'de uyarı.
3. Tarayıcıda `<urls.ledger_production>/health` adresini açın. Yanıt `{"status":"ok"}` olmalı.
4. `main`'e yapılan push yeni bir pipeline başlatır: staging dağıtımı ve üretim rollout alt pipeline'ı. **Doğrudan push edilen commit'lerin bir MR'ı olmadığı için rollout `supervised` olarak çalışır.** **Build > Pipelines** > ilgili pipeline > alt (downstream) pipeline > `promote` işi > **Run** ile terfiyi elle yapın.
5. **İlk üretim dağıtımından sonra bootstrap'i aynı bayraklarla bir kez daha çalıştırın.** Bu, `riskgate-ops` servisini yer tutucu (placeholder) imajdan gerçek RiskGate imajına taşır. Incident flow'un MCP sorguları buna ihtiyaç duyar.

### 8.5 İsteğe bağlı ekler

- **MCP anahtarları:** bootstrap, MCP sunucusu için bir `reader` ve bir `operator` anahtarı üretir ve Secret Manager'da saklar. Script'in son çıktısı, anahtarları okumak için gereken `gcloud secrets versions access ...` komutunu yazdırır. Bu komutu aynı Docker imajında çalıştırın. Anahtarları asla commit etmeyin.
- **Feature flag:** **Deploy > Feature flags > New feature flag** ile `calibration-panel` bayrağını oluşturun. **Configure** düğmesi, Ledger'ın ihtiyaç duyduğu Instance ID'yi gösterir: `RISKGATE_UNLEASH_INSTANCE_ID`, `RISKGATE_GITLAB_PROJECT_ID` ile birlikte. Bunların Ledger servislerine nasıl verileceği [infra/README.md](../infra/README.md) dosyasında anlatılıyor.

---

## 9. (İsteğe bağlı) IDE'den MCP sunucusunu kullanma

1. `.gitlab/duo/mcp.json.example` dosyasını `%APPDATA%\GitLab\duo\mcp.json` konumuna kopyalayın (Linux ve macOS'ta `~/.gitlab/duo/mcp.json`).
2. `riskgate-ops` URL'sini (`urls.ops` + `/mcp`) ve bir okuma (reader) anahtarını girin.
3. VS Code veya JetBrains'i yeniden başlatın. GitLab Duo Agentic Chat'te şunu sorun: "Is the production Ledger healthy?"
4. Bu dosyayı **asla commit etmeyin**. `.gitignore` zaten hariç tutuyor.

---

## 10. Demoyu çalıştırma sırası

Demo issue'larının tam başlık ve metinleri [DEMO_SCRIPT.md](DEMO_SCRIPT.md) dosyasında. Issue'ları **sırayla ve tek tek** açın. Birinin bütün pipeline'ları bitmeden sıradakine geçmeyin.

**Ön kontrol:**
- [ ] `main` pipeline'ı yeşil.
- [ ] `<urls.ledger_production>/health` yanıt veriyor.
- [ ] Bootstrap ilk üretim dağıtımından sonra ikinci kez çalıştırıldı, yani `riskgate-ops` gerçek imajda (8.4, adım 5).
- [ ] İki flow etkin ve tetikleyicileri açık (**AI > Triggers**).
- [ ] 4. adımdaki etiketlerin hepsi var.
- [ ] `RISKGATE_GITLAB_TOKEN` ve `RISKGATE_INCIDENT_FLOW_CONSUMER_ID` tanımlı.
- [ ] `RISKGATE_CHAOS_CANARY_FAULT_RATE` **tanımlı değil**.

**Sıra:**
1. **Issue A (hands-off):** **Plan > Issues > New issue** (yeni sürümlerde liste **Work items** adıyla geçer). **Description template** menüsünden **RiskGate task** şablonunu seçin, metni DEMO_SCRIPT'teki ile değiştirin ve **Create issue**. Issue'da `riskgate:summary` notu "promoted" sonucuyla gelene kadar bekleyin.
2. **Issue B (supervised):** issue'yu açın. Flow plan onayında durur: **AI > Sessions** > oturum > **Approve**. MR kendiliğinden birleşir. `main` pipeline'ının alt pipeline'ında `promote` işi sizi bekler: **Run**.
3. **Issue C (assisted):** issue'yu açın ve planı onaylayın. MR'da `riskgate::assisted` etiketi ve insan incelemesi isteyen not görünür. **MR'ı birleştirmeyin.** Kayıttan sonra **Close merge request** ile kapatın.
4. **Issue D (kötü gün):**
   1. Önce `RISKGATE_CHAOS_CANARY_FAULT_RATE` = `0.5` değişkenini ekleyin.
   2. Issue D'yi açın. MR kendiliğinden birleşir.
   3. Üretim canary'sinde `canary:analyze` başarısız olur ve `rollback` işi başlar. **Bu iş başlar başlamaz değişkeni silin.** Silmezseniz revert'in kendi canary'si de hata enjeksiyonuna uğrar.
   4. Incident issue'su açılır ve incident flow başlar: kök neden notu ve `riskgate-revert` etiketli revert MR'ı gelir.
   5. Gate revert'i doğrular ve `hands-off` verir. Revert kendiliğinden birleşir ve `main` yeniden yeşile döner.
   6. Dikkat: incident issue'su `riskgate` etiketiyle açıldığı için **Work item > Created** tetikleyicisi delivery flow'u da başlatabilir. Delivery oturumu incident'ı bir görev gibi planlamaya başlarsa, o oturumu **AI > Sessions** üzerinden durdurun.
5. Ledger panosunun ekran görüntüsünü alın. Bütün bağlantıları [STAGES.md](STAGES.md) dosyasına, ardından README'deki aşama ve "Where to look" tablolarına yazın. Son teslimden önce `main`'e gönderin.

---

## 11. Video kaydı

Ayrıntılı senaryo, anlatım metni, OBS ayarları ve YouTube ayarları [DEMO_SCRIPT.md](DEMO_SCRIPT.md) dosyasında. Özet:

- [ ] Süre **en fazla 2:50**. Jüri 3:00'ten sonrasını izlemek zorunda değil.
- [ ] Anlatım **İngilizce**. Kendi sesiniz ya da lisansı yayına izin veren bir yapay zekâ sesi olabilir.
- [ ] OBS: 1920 x 1080, 30 FPS, MP4, 48 kHz ses.
- [ ] Müzik yok, ya da lisansı olan telifsiz müzik. Üçüncü taraf logo veya stok görüntü eklemeyin.
- [ ] Ekranda token, e-posta veya kişisel sayfa görünmesin.
- [ ] İngilizce `.srt` altyazı dosyası.
- [ ] Bekleme süreleri kesilmiş olsun. Açıklamaya "Waiting time is cut. The production failure is injected on purpose." notunu ekleyin.
- [ ] YouTube'da **Unlisted** veya **Public** (Private olmaz). Ayrıca "Made for kids: No" ve "Allow embedding" açık olmalı.
- [ ] Bağlantıyı oturum açmamış bir tarayıcı penceresinde test edin.

---

## 12. Devpost formunu tamamlama

Taslak metin `docs/hackathon/devpost_submission.md` dosyasında. **Yapıştırmadan önce metni bu deponun gerçekten yaptıklarıyla uyumlu hale getirin.** Taslakta düzeltilmesi gereken ifadeler:

| Taslaktaki ifade | Gerçek durum |
|---|---|
| Terraform, GitLab-managed state ile | Sandbox'ta GitLab-managed state yok. Durum (state) GCS bucket'ında tutuluyor ve araç OpenTofu. |
| Güvenlik triyajı yapan ve düzeltme commit'leyen ajan | Böyle bir ajan yok. Tarayıcı bulguları gate'e girdi olarak giriyor. |
| Custom agent'lar güvenlik triyajı ve sürüm notları yapıyor | Tek custom agent `riskgate-explainer`. Sürüm notları semantik incelemeden üretiliyor. |
| Orta riskte flow, üretimden önce Human Input adımında bekliyor | Supervised değişiklik alt pipeline'daki elle çalıştırılan `promote` işinde bekliyor. Human Input adımı plan onayı için. |
| Yüksek riskte flow birleştirmeden önce bekliyor | Gate auto-merge yapmıyor ve insan incelemesi isteyen not bırakıyor. Birleştirmeyi insan yapıyor. |
| Orta riskli özellikler feature flag arkasında karanlık yayınlanıyor | Böyle bir şey yok. Feature flag yalnızca Ledger'ın kalibrasyon panelini açıp kapatıyor. |
| İzleme ajanı trafiği geri kaydırıp incident açıyor | Canary analizi ve `rollback` işi deterministik. Ardından incident issue'su, Flows API ile başlatılan incident flow ve doğrulanmış revert geliyor. Duo CLI ile izleme (`monitor:agent`) isteğe bağlı. |
| Tek bir orkestratör flow | İki flow var: delivery ve incident. Incident flow'u CI, Flows REST API ile başlatıyor. |
| Bileşenler: Agent, AI Task, Tool, Human Input | Flow'larda Agent, deterministik Tool adımları ve Human Input kullanılıyor. |
| Tetikleyiciler: issue oluşturma, MR olayları, mention | Tetikleyiciler: **Work item created** ve **Mention**. MR tarafını CI pipeline'ları yürütüyor. |

**Doldurulacak alanlar:**

1. **Step 1, Project overview:** project name ve elevator pitch.
2. **Step 2, Project details:**
   - "About the project": güncellenmiş metin. "Challenges", "Accomplishments" ve "What we learned" bölümlerini gerçekte yaşadıklarınızla doldurun. Uydurma sayı yazmayın.
   - **Built with** etiketleri.
   - **Try it out links:** GitLab proje URL'si ve Ledger URL'si.
   - **Video demo link:** YouTube bağlantısı.
   - **Image gallery:** `docs/assets/cover.png` ve birkaç ekran görüntüsü (rapor notu, alt pipeline, Ledger panosu).
3. **Step 3, Additional info:**
   - Special prizes: işaretlemeyin ("Most Environmentally Impactful" seçilmedi).
   - Country of residence: Turkey. Organization: boş.
   - GitLab project URL: showcase projesi.
   - Path and autonomy level: **Start Fresh**, **Hands-off**.
   - DevSecOps stages: dokuzu da (Plan, Create, Verify, Package, Secure, Release, Configure, Monitor, Govern).
   - Deployed URL: Ledger üretim URL'si.
   - Testing instructions ve "How the project meets the main technology requirement": güncellenmiş metin.
4. **Uygunluk (eligibility) onay kutuları (3 adet):** her birini **kendiniz okuyup kendiniz işaretleyin**. Bunlar hukuki beyanlardır ve başkası, bir yapay zekâ asistanı da dahil, sizin yerinize işaretleyemez.
5. **Şartlar (terms):** resmi kuralları okuyun ve kabulü **kendiniz** yapın: <https://gitlab-transcend.devpost.com/rules>
6. **Submit:** 27 Ekim 2026, 16:00'dan (TR) önce gönderin. Ardından proje sayfasının "Submitted" durumunda olduğunu ve herkese açık göründüğünü kontrol edin.

---

## 13. Teslimden sonra: dondurma

Kurallar, sonuçlar açıklanana kadar depoya, videoya ve başvuruya dokunulmamasını istiyor. Değişiklik yapmak uygunluğunuzu riske atar.

- [ ] **AI > Triggers** altındaki bütün flow tetikleyicilerini kapatın.
- [ ] **Build > Pipeline schedules** altındaki zamanlanmış pipeline'ları (kalibrasyon dahil) devre dışı bırakın.
- [ ] `main`'e push etmeyin. Çalışmaya devam edecekseniz projeyi fork'layın veya kopyalayın.
- [ ] Cloud Run servisleri sonuçlar açıklanana kadar (yaklaşık 16 Kasım) **açık kalsın**. Kapanırsa diskalifiye edilmezsiniz ama puanınız düşebilir.
- [ ] Sonuçlardan sonra: token'ı iptal edin (**Access tokens > Revoke**) ve gerekmiyorsa Google Cloud projesini kapatın.

---

## Sorun giderme

| Belirti | Kontrol |
|---|---|
| Issue açılınca flow başlamıyor | `riskgate` etiketi var mı ve issue'ya eklendi mi? Tetikleyici **AI > Triggers** altında açık mı? Yedek plan: servis hesabını mention edin (6.6). |
| "Your request was valid but Workflow failed to complete it" | Depoda en az bir commit olmalı. 3. adımı tamamlayın. |
| Gate rapor ve etiket koymuyor | `RISKGATE_GITLAB_TOKEN` eksik ya da yanlışlıkla "Protected". Job logunda yazma adımlarının atlandığına dair uyarı görünür. |
| `incident --start-flow` 401 veriyor | Flows API PAT ister, job token reddedilir. Değişkeni kontrol edin. |
| Flow, Ledger'a veya MCP sunucusuna erişemiyor | Grup, projelerin ağ politikasını genişletmesine izin vermiyorsa `agent-config.yml` içindeki `allowed_domains` yok sayılır. Onboarding issue'nuzda sorun. |
| Ayar sayfası 403 veriyor | Developer + AI rolü bazı proje ayarlarını değiştiremez. Hata metnini onboarding issue'nuza yazın. |
| Duo'da "No credits remain" | Onboarding issue'nuzda veya Discord'da sorun. Demoyu olabildiğince erken kaydedin. |
| Plan onayı adımı görünmüyor | Oturum logunu **AI > Sessions** altında inceleyin ve hata metnini onboarding issue'nuza yazın. |
