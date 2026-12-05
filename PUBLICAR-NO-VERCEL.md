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
   Cada conta precisa ser **Profissional** (Criador ou Empresa).
   1. Em developers.facebook.com › *Meus apps* › **Criar app** › caso de uso *Outro* › tipo **Empresa**.
   2. No app, adicione o produto **Instagram** › **Configuração da API com login do Instagram**.
   3. Em *Funções do app › Funções*, adicione cada uma das 5 contas como **Testador do Instagram**. Em cada conta, aceite o convite em
      instagram.com › Configurações › *Apps e sites* › *Convites de testador*.
   4. Volte em *Configuração da API com login do Instagram* › **Gerar tokens de acesso** › *Adicionar conta* › entre com a conta › copie o token.
   5. No app Auditoria: **Integrações › Instagram ao vivo** › cole o token na linha do perfil › **Salvar**. Repita para os 5.
   O app não precisa de revisão da Meta (as contas são suas). Ele lê o mais rápido que o limite da Meta permite, desacelera sozinho
   quando o uso passa de 50% e renova cada token toda semana. Integrações mostra a conta, o intervalo, o uso e qualquer erro.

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
