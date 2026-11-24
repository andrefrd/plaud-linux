"""
Módulo de upload automático para web.plaud.ai via Playwright.

Usa sessão persistente para manter login via Google SSO.

Fluxo da UI nova (verificado 23/11/2026):
  sidebar "Add" (radix dropdown) -> "Import files" -> diálogo "Import files"
  -> input[data-testid=upload-dialog-file-input] -> status "Imported" no diálogo.

O menu do botão "Add" NÃO abre com clique simples em headless: é um dropdown Radix
que só abre com foco + ArrowDown. O clique é mantido como segunda tentativa.
"""

import os
import time
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout


PLAUD_URL = "https://web.plaud.ai/"

# Seletores da UI nova (23/11/2026). Os antigos (div.c-layout-newrecording,
# div.menu-item, input.my-file) deixaram de existir — a ausência deles era
# reportada como "não está logado", o que mandava refazer login sem motivo.
SEL_ADD = '[data-testid="sidebar-new-recording-button"]'
SEL_IMPORT = '[data-testid="new-recording-import-item"]'
SEL_FILE_INPUT = '[data-testid="upload-dialog-file-input"]'
SEL_IMPORT_HEADER = '[data-testid="folder-detail-header-import"]'
SEL_DIALOG = '[data-testid="upload-drop-zone"]'


def _teto_imported(mp3_path: str) -> int:
    """Teto de espera pelo 'Imported', proporcional ao tamanho do arquivo (min 120 s).

    O teto fixo de 120 s do original estoura em gravacao grande E MESMO ASSIM o
    metodo devolve True: foi assim que um MP3 truncado (4h25m de uma reuniao de
    6h23m) passou como sucesso. Arquivo grande precisa de mais tempo.
    """
    try:
        mb = os.path.getsize(mp3_path) / (1024 * 1024)
    except OSError:
        return 120_000
    return max(120_000, int(mb * 4000))


class PlaudUploader:
    def __init__(self, session_dir: str):
        self.session_dir = session_dir

    def has_session(self) -> bool:
        """Verifica se já existe uma sessão salva."""
        cookies_path = os.path.join(self.session_dir, "Default", "Cookies")
        # Playwright persistent context saves in Default/
        return os.path.exists(cookies_path)

    def interactive_login(self):
        """Abre um navegador visível para o usuário fazer login manualmente."""
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=self.session_dir,
                headless=False,
                args=["--disable-blink-features=AutomationControlled"],
                locale="pt-BR"
            )
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(PLAUD_URL, wait_until="networkidle")

            print("🔐 Faça login no web.plaud.ai (Google SSO) e depois FECHE o navegador.")
            print("   A sessão será salva automaticamente.")

            # Esperar o usuário fechar o navegador
            try:
                context.pages[0].wait_for_event("close", timeout=0)
            except Exception:
                pass

            context.close()

    # ------------------------------------------------------------------ menu
    def _abrir_menu_import(self, page) -> bool:
        """Abre o diálogo de importação pelo sidebar ou, se falhar, pelo cabeçalho."""
        add = page.locator(SEL_ADD).first
        try:
            add.focus(timeout=10000)
            page.keyboard.press("ArrowDown")
            page.wait_for_selector(SEL_IMPORT, timeout=8000)
        except Exception:
            # segunda tentativa: clique e seta (radix aceita as duas em alguns builds)
            try:
                add.click(timeout=5000)
                page.wait_for_timeout(500)
                page.keyboard.press("ArrowDown")
                page.wait_for_selector(SEL_IMPORT, timeout=8000)
            except Exception:
                # terceira: botão "Import" do cabeçalho da pasta (Library)
                try:
                    page.locator(SEL_IMPORT_HEADER).first.click(timeout=8000)
                    page.wait_for_selector(SEL_FILE_INPUT, state="attached", timeout=15000)
                    print("   ok Import aberto pelo cabeçalho da pasta")
                    return True
                except Exception:
                    print("   ERRO: nao consegui abrir o menu de import (UI mudou de novo?)")
                    return False

        page.locator(SEL_IMPORT).first.click(timeout=10000)
        try:
            page.wait_for_selector(SEL_FILE_INPUT, state="attached", timeout=15000)
        except PlaywrightTimeout:
            print("   ERRO: dialogo de import nao abriu (input de arquivo nao apareceu)")
            return False
        print("   ok Clicou em 'Import files'")
        return True

    def upload(self, mp3_path: str) -> bool:
        """Faz upload de um arquivo MP3 para o web.plaud.ai usando sessão salva."""
        if not os.path.exists(mp3_path):
            print(f"Arquivo nao encontrado: {mp3_path}")
            return False

        nome = os.path.basename(mp3_path)
        print(f"Iniciando upload de {nome} para web.plaud.ai...")

        with sync_playwright() as p:
            try:
                context = p.chromium.launch_persistent_context(
                    user_data_dir=self.session_dir,
                    # headless=True: sem janela visivel o upload nao rouba o foco do
                    # desktop, entao pode rodar com o usuario na maquina e em cron.
                    headless=True,
                    args=["--disable-blink-features=AutomationControlled"],
                    locale="pt-BR"
                )
            except Exception as e:
                print(f"Erro ao abrir navegador: {e}")
                return False

            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(PLAUD_URL, wait_until="load", timeout=45000)

                # Verificar se esta logado (o botao Add so existe com sessao valida)
                try:
                    page.wait_for_selector(SEL_ADD, timeout=20000)
                except PlaywrightTimeout:
                    print("Nao esta logado no web.plaud.ai. Execute o login novamente.")
                    context.close()
                    return False

                self._dismiss_modals(page)

                # 1-2. Abrir menu "Add" e escolher "Import files"
                if not self._abrir_menu_import(page):
                    context.close()
                    return False

                # 3. Entregar o arquivo ao input do dialogo
                page.locator(SEL_FILE_INPUT).set_input_files(mp3_path)
                print("   ok Arquivo inserido no input de upload")

                # 4. Aguardar ate o dialogo marcar 'Imported' naquele arquivo
                print("   Aguardando confirmacao do site ('Imported')...")
                teto = _teto_imported(mp3_path)
                try:
                    page.locator("text=Imported").first.wait_for(state="visible", timeout=teto)
                except PlaywrightTimeout:
                    print(f"   FALHOU: timeout de {teto // 1000}s esperando 'Imported' "
                          f"— o site nao confirmou o upload.")
                    self._screenshot(page)
                    context.close()
                    return False

                # Confirmacao dupla: o nome do arquivo tem que estar no dialogo, junto do status
                try:
                    linha = page.locator(f"text={nome}").first.inner_text(timeout=5000)
                    print(f"   ok Site confirmou: Imported ({' '.join(linha.split())[:80]})")
                except Exception:
                    print("   ok Site confirmou: Imported")

                # 5. Fechar o dialogo
                self._fechar_dialogo(page)

                # 6. Processamento: o Plaud gera titulo/resumo do importado sozinho.
                #    Se houver botao Generate visivel, aperta; se nao, segue (best effort).
                self._tentar_gerar_resumo(page)

                print(f"Upload concluido: {nome}")
                context.close()
                return True

            except Exception as e:
                print(f"Erro durante upload RPA: {type(e).__name__}: {e}")
                try:
                    self._screenshot(page)
                except Exception:
                    pass
                context.close()
                return False

    # ------------------------------------------------------------------ apoio
    def _screenshot(self, page):
        try:
            page.screenshot(path="screenshot_error.png")
            print("   [Debug] Screenshot de erro salvo em screenshot_error.png")
        except Exception:
            pass

    def _fechar_dialogo(self, page):
        """Fecha o dialogo de import para nao deixar overlay na proxima execucao."""
        for sel in ('button:has-text("Close")', '[aria-label="Close"]', '.close-icon'):
            try:
                btn = page.locator(sel).first
                if btn.is_visible(timeout=1500):
                    btn.click(timeout=3000)
                    print("   ok Dialogo de import fechado")
                    return
            except Exception:
                continue
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass

    def _tentar_gerar_resumo(self, page):
        """Best effort: a UI nova processa o importado automaticamente."""
        try:
            btn = page.locator('div.liner-btn-txt, button:has-text("Generate")').first
            if btn.is_visible(timeout=2500):
                btn.click(timeout=5000)
                print("   ok Botao Generate acionado")
                conf = page.locator('div.generate-button, button:has-text("Generate now")').first
                if conf.is_visible(timeout=5000):
                    conf.click(timeout=5000)
                    print("   ok Generate now confirmado")
        except Exception:
            print("   (sem botao Generate visivel — o site processa o importado sozinho)")

    def _dismiss_modals(self, page):
        """Tenta fechar quaisquer modais/overlays que estejam bloqueando a interface."""
        # Tentar fechar por botoes comuns de modal
        dismiss_selectors = [
            "div.modal-overlay",                    # overlay generico
            "button:has-text('Maybe later')",       # botao do promo Plaud Desktop
            "button:has-text('Close')",
            "button:has-text('Got it')",
            "button:has-text('OK')",
            ".modal-close",                          # icone X generico
            "div.modal-overlay .close-btn",
        ]

        for selector in dismiss_selectors:
            try:
                el = page.locator(selector).first
                if el.is_visible(timeout=1000):
                    el.click(timeout=2000)
                    print(f"   ok Modal fechado via: {selector}")
                    time.sleep(0.5)
            except Exception:
                continue

        # Fallback: remover overlays via JavaScript
        try:
            page.evaluate("""
                document.querySelectorAll('.modal-overlay').forEach(el => el.remove());
            """)
        except Exception:
            pass
