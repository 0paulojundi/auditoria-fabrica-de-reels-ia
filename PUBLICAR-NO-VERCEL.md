# Auditoria - Fábrica de Reels IA · como publicar no Vercel (plano grátis)

Esta pasta já está pronta. Você só precisa de 4 coisas: publicar, conectar o banco, colar as variáveis e publicar de novo.

## 1. Publicar a pasta
Precisa do Node.js (já instalado neste PC). No PowerShell, dentro desta pasta:

```powershell
cd "D:\Vídeos Claude\Auditoria - Fabrica de Reels IA"
npx vercel
```
- Ele abre o navegador para você entrar na sua conta Vercel (pode usar o GitHub ou e-mail).
- Responda: *Set up and deploy?* **Y** · *Which scope?* sua conta · *Link to existing project?* **N** ·
  *Project name?* `auditoria-fabrica-reels` · *In which directory is your code?* `./` · *Modify settings?* **N**.
- No fim ele mostra um endereço `https://auditoria-fabrica-reels-....vercel.app`. Ainda não vai funcionar direito: faltam os passos 2 e 3.

> Alternativa sem terminal: suba esta pasta para um repositório **privado** no GitHub e, em vercel.com › Add New › Project, importe o repositório.

## 2. Conectar o banco de dados (grátis)
No site do Vercel, abra o projeto › aba **Storage** › **Create Database** › **Upstash** › **Upstash for Redis** › plano **Free** › região São Paulo (gru1) se houver › **Connect** ao projeto.
Ele cria sozinho as variáveis `KV_REST_API_URL` e `KV_REST_API_TOKEN`.

## 3. Colar as variáveis
Abra o arquivo **`D:\Vídeos Claude\Auditoria - VARIAVEIS DO VERCEL (nao publicar).env`** (fica FORA desta pasta de propósito, porque tem as suas chaves).
No Vercel: projeto › **Settings** › **Environment Variables** › **Import .env** (ou cole o conteúdo inteiro no campo *Key*) › marque Production, Preview e Development › **Save**.

São elas: `SECRET_KEY`, `CRON_SECRET`, `SYNC_TOKEN`, `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUB`,
`KIWIFY_CLIENT_ID`, `KIWIFY_CLIENT_SECRET`, `KIWIFY_ACCOUNT_ID`, `KIWIFY_WEBHOOK_TOKEN` e as 5 `BUFFER_KEY_...`.

## 4. Publicar de novo (para valer)
```powershell
npx vercel --prod
```
Abra o endereço, entre com a sua conta de admin (`0paulojundi`) e pronto.

## Depois de publicado (uma vez só)
1. **Integrações › Conectar webhook na Kiwify**: as vendas passam a chegar na hora, com notificação.
2. **Ative as notificações** no banner do topo, em cada aparelho (no iPhone: Compartilhar › Adicionar à Tela de Início, e ative pelo app).
3. **Instale o app**: botão *Instalar app* (Chrome/Edge no PC e Android) ou *Adicionar à Tela de Início* (iPhone).
4. **Links de rastreio**: em Integrações estão os links `https://fabricadereelsia.netlify.app/?sck=COMO` etc. Coloque cada um na bio do perfil. A API da Kiwify não informa o cupom usado, então o link garante que a venda conte para o perfil certo; se o webhook trouxer o cupom, ele também é usado (Integrações mostra se veio).
5. **Insights da segunda-feira**: no arquivo `D:\Vídeos Claude\Agendamento Automático\.env`, preencha `AUDITORIA_URL=` com o endereço do app. A revisão semanal roda `python -m postflow publicar-insights` e os insights aparecem na página de cada perfil.
6. (Opcional) **Avisos de vídeo em até 10 min**: o Vercel grátis lê a Buffer 1 vez por hora. Para ficar quase em tempo real, crie conta grátis em cron-job.org e agende a URL
   `https://SEU-APP.vercel.app/api/cron?key=VALOR_DO_CRON_SECRET` a cada 10 minutos.

7. (Opcional) **YouTube ao vivo**: views, curtidas e comentários do YouTube direto da fonte, com atraso de minutos (a Buffer atualiza 1x por dia).
   Em console.cloud.google.com: crie um projeto › *APIs e serviços* › *Biblioteca* › **YouTube Data API v3** › *Ativar* ›
   *Credenciais* › *Criar credenciais* › **Chave de API**. Restrinja a chave à YouTube Data API v3.
   No Vercel, adicione a variável `YOUTUBE_API_KEY` com a chave e faça Redeploy. Integrações mostra "Ligado" quando funcionar.
   Grátis: cerca de 3 mil dos 10 mil pontos diários com o app aberto o dia todo.

8. (Opcional) **Instagram ao vivo**: curtidas e comentários quase na hora; views, alcance, salvos e compartilhamentos assim que a Meta libera (pode atrasar até 48 h).
   Cada conta precisa ser **Profissional** (Criador ou Empresa). Apps novos da Meta usam o **Login unificado** (o app Auditoria aceita esse token e também o antigo, que começa com "IG").
   1. Em developers.facebook.com › *Meus apps* › **Criar app** › caso de uso **Gerenciar mensagens e conteúdo no Instagram**.
   2. O app precisa pertencer a um **portfólio empresarial** (Business Manager), senão a aba do passo 3 não aparece: em *Configurações do app › Básico*, ligue o app ao portfólio.
   3. *Casos de uso* › **Gerenciar mensagens e conteúdo no Instagram** › **Personalizar** › aba **Configuração da API com Login unificado**.
   4. **Criar nova configuração**: em validade do token escolha a mais longa (de preferência *nunca expira*); em permissões, mantenha *instagram_basic* e adicione **instagram_manage_insights**. Em *URL de redirecionamento*, use o endereço do app (https://SEU-APP.vercel.app/). Salve.
   5. **Gerar tokens de acesso** › *Adicionar conta* › convide cada uma das 5 contas como **Testador do Instagram**. Em cada conta, aceite em instagram.com › Configurações › *Permissões do site* › *Apps e sites* › *Convites de testador*.
   6. Clique em **Gerar token** ao lado da conta, entre com ela e **copie o token na hora** (ele aparece uma vez só).
   7. No app Auditoria: **Admin › Integrações › Instagram ao vivo** › cole o token na linha do perfil › **Salvar**. O app mostra o @ conectado. Repita para os 5.
   **Se a Meta não liberar o Login unificado**, use o token do Facebook (Graph API Explorer):
   1. Cada conta do Instagram precisa ser **Profissional** e estar **ligada a uma Página do Facebook** (Instagram › Configurações › Central de Contas, ou na Página › Configurações › Contas vinculadas › Instagram).
   2. Abra developers.facebook.com/tools/explorer › em *Aplicativo da Meta* escolha o seu app › *Usuário ou Página*: **Token do usuário**.
   3. Em *Permissões*, adicione: `instagram_basic`, `instagram_manage_insights`, `pages_show_list`, `pages_read_engagement` e `business_management` › **Generate Access Token** › entre e marque as 5 Páginas/contas.
   4. Clique no ícone (i) ao lado do token › **Abrir na Ferramenta de token de acesso** › **Estender token de acesso** › copie o token longo.
   5. Cole esse mesmo token na linha de cada perfil em **Integrações › Instagram ao vivo**. O app acha a conta certa pelo nome do perfil e guarda o token da Página (que não vence quando vem de um token longo).

   O app lê o mais rápido que o limite da Meta permite e desacelera sozinho quando o uso passa de 50%. Se aparecer "Token inválido ou vencido" em Integrações, gere outro e cole de novo.

9. (Opcional) **TikTok · Research API**: views, curtidas, comentários e compartilhamentos públicos direto do TikTok.
   Só funciona com acesso aprovado à Research API (programa de pesquisa acadêmica do TikTok; uso comercial não é permitido pelos termos).
   O TikTok atualiza esses números com atraso, e vídeos novos podem levar alguns dias para aparecer.
   1. Em developers.tiktok.com › *Research API* › faça a solicitação e aguarde a aprovação.
   2. No app aprovado, copie o **Client key** e o **Client secret**.
   3. No Vercel, adicione as variáveis `TIKTOK_CLIENT_KEY` e `TIKTOK_CLIENT_SECRET` e faça Redeploy.
   4. No app Auditoria: **Admin › Integrações › TikTok · Research API**. O @ de cada perfil vem sozinho dos links da Buffer; se faltar algum, digite e clique em **Salvar e ler agora**.
   Limite: 1.000 pedidos por dia. O app lê as 5 contas juntas a cada ~2 min (os últimos 30 dias) e os vídeos de até 180 dias em rodízio, a cada 2 h.

## Contas criadas
| Usuário | Cargo | Vê |
|---|---|---|
| 0paulojundi | Admin | tudo + contas + integrações |
| murilo | Gestor | Como Funciona Aquilo (cupom COMO) |
| yuri | Gestor | John Sofredor (SOFREDOR) |
| miguel | Gestor | Diário De Um Claude (DIARIO) |
| joao | Gestor | Chef Claude (CHEF) |
| kimberly | Gestor | Um Claude Por Dia (CLAUDE) |

As senhas são as que você definiu (guardadas só como hash em `painel/data/usuarios_inicial.json`). Cada pessoa pode trocar a própria em *Conta*.

## Testar no PC antes (opcional)
```powershell
cd "D:\Vídeos Claude\Auditoria - Fabrica de Reels IA"
python rodar_local.py
```
Abre em http://localhost:8060 (usa um arquivo local no lugar do banco).

## Limites conhecidos
- Métricas vêm da Buffer: atualizam ~1x por dia; TikTok e YouTube atrasam 24–48 h; param após 30 dias (90 no YouTube).
- A Kiwify não informa o cupom na API: a venda é atribuída pelo cupom (se o webhook trouxer) ou pelo link `?sck=`. Venda sem nenhum dos dois aparece como "Sem cupom" (só o admin vê).
- Vendas mostradas: últimos 30 dias.
