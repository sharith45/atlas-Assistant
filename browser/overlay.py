"""Overlay PyQt6 del HUD del navegador, con señales para mostrar el pensamiento y el streaming."""

import os
import sys
if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass
else:
    os.environ["QT_QPA_PLATFORM"] = "xcb"
import subprocess
import re
import threading
import time
import math

try:
    from PyQt6.QtWidgets import QApplication, QWidget
    from PyQt6.QtCore import Qt, QTimer, QRectF, pyqtSignal
    from PyQt6.QtGui import QPainter, QPen, QColor, QFont, QBrush, QLinearGradient, QRadialGradient, QPainterPath
    HAS_PYQT = True
except ImportError:
    HAS_PYQT = False

# Overlay del HUD con PyQt6
BaseClass = QWidget if HAS_PYQT else object

class TrackingHUDOverlay(BaseClass):
    # Señales para comunicación segura entre hilos (IPC con el controlador del agente)
    thought_signal = pyqtSignal(str)
    stream_start_signal = pyqtSignal(str)
    stream_chunk_signal = pyqtSignal(str)
    clear_thought_signal = pyqtSignal()
    hud_active_signal = pyqtSignal(bool)
    exit_signal = pyqtSignal()

    def __init__(self):
        if not HAS_PYQT:
            return
        super().__init__()
        
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | 
            Qt.WindowType.WindowStaysOnTopHint | 
            Qt.WindowType.WindowTransparentForInput |
            Qt.WindowType.Tool |
            Qt.WindowType.BypassWindowManagerHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        
        self.thought_signal.connect(self.on_thought_received)
        self.stream_start_signal.connect(self.on_stream_start_received)
        self.stream_chunk_signal.connect(self.on_stream_chunk_received)
        self.clear_thought_signal.connect(self.on_clear_thought_received)
        self.hud_active_signal.connect(self.on_hud_active_received)
        self.exit_signal.connect(QApplication.quit)
        
        screen = QApplication.primaryScreen()
        self.current_screen = screen
        self.setGeometry(screen.geometry())
        
        self.target_geom = None # (x, y, w, h)
        self.target_win_id = None
        self.target_title = "Buscando navegador..."
        self.hud_active = True
        
        self.phase = 0.0          # Fase de respiración 0..1 (ciclo completo de 4.4 segundos)
        self.spinner_angle = 0
        self.show_cursor = True
        self.hud_opacity = 0.0  # Fundido de entrada al abrir.
        self.neural_activity = 0.0  # 0.0 reposo .. 1.0 tecleo activo
        
        self.target_thought = ""
        self.displayed_thought = ""
        self.thought_active = False
        
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_tracking)
        self.timer.start(150)
        
        self.spinner_timer = QTimer(self)
        self.spinner_timer.timeout.connect(self.update_spinner)
        self.spinner_timer.start(16)
        
        self.typewriter_timer = QTimer(self)
        self.typewriter_timer.timeout.connect(self.tick_typewriter)
        self.typewriter_timer.start(15)
        
        self.cursor_timer = QTimer(self)
        self.cursor_timer.timeout.connect(self.toggle_cursor)
        self.cursor_timer.start(500)

    # Slots que procesan las señales en el hilo de Qt.
    def on_thought_received(self, text):
        self.target_thought = text
        self.displayed_thought = ""
        self.thought_active = True
        self.update()

    def on_stream_start_received(self, chunk):
        self.target_thought = chunk
        self.displayed_thought = ""
        self.thought_active = True
        self.update()

    def on_stream_chunk_received(self, chunk):
        self.target_thought += chunk
        self.thought_active = True
        self.update()



    def on_clear_thought_received(self):
        """Limpia el texto del pensamiento de forma inmediata (sin delay ni fade)."""
        self.thought_active = False
        self.target_thought = ""
        self.displayed_thought = ""
        self.neural_activity = 0.0
        self.update()

    def on_hud_active_received(self, active):
        self.hud_active = active
        if active:
            self.show()
        else:
            self.hide()

    def closeEvent(self, event):
        try:
            self.timer.stop()
            self.spinner_timer.stop()
            self.typewriter_timer.stop()
            self.cursor_timer.stop()
        except Exception:
            pass
        super().closeEvent(event)

    def toggle_cursor(self):
        try:
            self.show_cursor = not self.show_cursor
            self.update()
        except RuntimeError:
            pass

    def update_spinner(self):
        try:
            self.spinner_angle = (self.spinner_angle + 6) % 360
            self.phase = (self.phase + 0.016 / 4.4) % 1.0
            
            # Disminuir suavemente la actividad neuronal con el paso del tiempo (decay a 60 FPS)
            if self.neural_activity > 0.0:
                self.neural_activity = max(0.0, self.neural_activity - 0.02)
                
            if self.target_geom:
                if self.hud_opacity < 1.0:
                    self.hud_opacity = min(1.0, self.hud_opacity + 0.08)
            else:
                self.hud_opacity = max(0.0, self.hud_opacity - 0.15)
                
            self.update()
        except RuntimeError:
            pass

    def tick_typewriter(self):
        try:
            if self.thought_active and len(self.displayed_thought) < len(self.target_thought):
                self.displayed_thought += self.target_thought[len(self.displayed_thought)]
                self.neural_activity = min(1.0, self.neural_activity + 0.35)
                self.update()
        except RuntimeError:
            pass

    # Seguimiento de la ventana del navegador.
    def find_target_window(self):
        ctrl = getattr(self, "controller", None)
        if ctrl:
            if not getattr(ctrl, "page", None) or ctrl.page.is_closed():
                return None

        if sys.platform == 'win32':
            try:
                import ctypes
                from ctypes import wintypes
                
                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32
                
                matching_windows = []

                GW_OWNER = 4
                GWL_EXSTYLE = -20
                WS_EX_TOOLWINDOW = 0x00000080

                WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
                
                def enum_windows_callback(hwnd, lParam):
                    if not user32.IsWindowVisible(hwnd):
                        return True
                    
                    class_buf = ctypes.create_unicode_buffer(256)
                    user32.GetClassNameW(hwnd, class_buf, 256)
                    class_name = class_buf.value
                    
                    if class_name == "Chrome_WidgetWin_1":
                        # Chromium usa la misma clase para la ventana y sus burbujas: sin filtrar
                        # las que tienen dueño o son tool window, una burbuja tomaría el marco.
                        if user32.GetWindow(hwnd, GW_OWNER):
                            return True
                        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
                            return True

                        pid = ctypes.c_ulong()
                        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                        h_process = kernel32.OpenProcess(0x1000, False, pid)
                        exe_path = ""
                        if h_process:
                            buf = ctypes.create_unicode_buffer(1024)
                            size = ctypes.c_ulong(1024)
                            if kernel32.QueryFullProcessImageNameW(h_process, 0, buf, ctypes.byref(size)):
                                exe_path = buf.value.lower()
                            kernel32.CloseHandle(h_process)
                        
                        if "atlas-ide" in exe_path or "vscode" in exe_path or "microsoft vs code" in exe_path:
                            return True
                            
                        # Excluye el Chrome de Google del usuario, que es su navegador personal.
                        if "google\\chrome\\application" in exe_path or "google/chrome/application" in exe_path:
                            return True
                            
                        if "ms-playwright" in exe_path or "chromium" in exe_path or "atlas_cache" in exe_path:
                            title_buf = ctypes.create_unicode_buffer(512)
                            user32.GetWindowTextW(hwnd, title_buf, 512)
                            matching_windows.append((hwnd, exe_path, title_buf.value))
                    return True
                
                user32.EnumWindows(WNDENUMPROC(enum_windows_callback), 0)
                
                if matching_windows:
                    return matching_windows[0][0]
            except Exception as e:
                print(f"⚠️ Error al buscar ventana objetivo en Windows: {e}")
            return None

        try:
            # wmctrl -x -l incluye la clase del programa y el perfil
            out_class = subprocess.check_output(["wmctrl", "-x", "-l"], stderr=subprocess.DEVNULL).decode("utf-8")
            
            for line in out_class.split("\n"):
                line_lower = line.lower()
                if any(kw in line_lower for kw in ["playwright", "ms-playwright", "atlas_cache"]) or ("chromium" in line_lower and "google" not in line_lower):
                    if "atlas-ide.atlas-ide" in line_lower:
                        continue
                    parts = line.split()
                    if parts and parts[0]:
                        return parts[0]
        except Exception as e:
            print(f"⚠️ Error al buscar ventana objetivo: {e}")
        return None

    def get_window_geometry(self, win_id):
        if sys.platform == 'win32':
            try:
                import ctypes
                user32 = ctypes.windll.user32
                dwmapi = ctypes.windll.dwmapi
                
                class RECT(ctypes.Structure):
                    _fields_ = [
                        ("left", ctypes.c_long),
                        ("top", ctypes.c_long),
                        ("right", ctypes.c_long),
                        ("bottom", ctypes.c_long),
                    ]
                
                hwnd = int(win_id)
                rect = RECT()
                # DWMWA_EXTENDED_FRAME_BOUNDS = 9
                hr = dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect))
                left, top, width, height = 0, 0, 0, 0
                if hr == 0:
                    left, top, width, height = rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
                elif user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    left, top, width, height = rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
                else:
                    return None

                # Convierte coordenadas físicas a lógicas en Windows con alto DPI.
                try:
                    cx = left + width // 2
                    cy = top + height // 2
                    scale = 1.0
                    from PyQt6.QtWidgets import QApplication
                    if QApplication.instance():
                        primary = QApplication.primaryScreen()
                        scale = primary.devicePixelRatio()
                        for screen in QApplication.screens():
                            s_scale = screen.devicePixelRatio()
                            sg = screen.geometry()
                            phys_left = sg.x() * s_scale
                            phys_top = sg.y() * s_scale
                            phys_width = sg.width() * s_scale
                            phys_height = sg.height() * s_scale
                            if phys_left <= cx < phys_left + phys_width and phys_top <= cy < phys_top + phys_height:
                                scale = s_scale
                                break
                    if scale > 0:
                        return int(left / scale), int(top / scale), int(width / scale), int(height / scale)
                except Exception as ex:
                    print(f"⚠️ Error al escalar coordenadas DWM: {ex}")
                return left, top, width, height
            except Exception:
                pass
            return None

        try:
            dec_id = str(int(win_id, 16))
            geom_out = subprocess.check_output(["xdotool", "getwindowgeometry", dec_id], stderr=subprocess.DEVNULL).decode("utf-8")
            pos_match = re.search(r"Position:\s*(\-?\d+),(\-?\d+)", geom_out)
            size_match = re.search(r"(?:Geometry|Size):\s*(\d+)x(\d+)", geom_out)
            if pos_match and size_match:
                x = int(pos_match.group(1))
                y = int(pos_match.group(2))
                w = int(size_match.group(1))
                h = int(size_match.group(2))
                return x, y, w, h
        except Exception:
            pass
        return None

    def get_screen_for_geometry(self, tx, ty, tw, th):
        cx = tx + tw // 2
        cy = ty + th // 2
        for screen in QApplication.screens():
            if screen.geometry().contains(cx, cy):
                return screen
        return QApplication.primaryScreen()

    def is_window_minimized(self, win_id):
        if sys.platform == 'win32':
            try:
                import ctypes
                return bool(ctypes.windll.user32.IsIconic(int(win_id)))
            except Exception:
                return False

        try:
            dec_id = str(int(win_id, 16))
            out = subprocess.check_output(["xprop", "-id", dec_id, "_NET_WM_STATE"], stderr=subprocess.DEVNULL).decode("utf-8")
            return "_NET_WM_STATE_HIDDEN" in out
        except Exception:
            return False

    def is_window_active(self, win_id):
        if sys.platform == 'win32':
            try:
                import ctypes
                return ctypes.windll.user32.GetForegroundWindow() == int(win_id)
            except Exception:
                return True

        try:
            active_dec = subprocess.check_output(["xdotool", "getactivewindow"], stderr=subprocess.DEVNULL).decode("utf-8").strip()
            dec_id = str(int(win_id, 16))
            return active_dec == dec_id
        except Exception:
            return True # Fallback a asumir activo si falla xdotool

    def get_window_title(self, win_id):
        raw_title = ""
        if sys.platform == 'win32':
            try:
                import ctypes
                hwnd = int(win_id)
                title_buf = ctypes.create_unicode_buffer(512)
                ctypes.windll.user32.GetWindowTextW(hwnd, title_buf, 512)
                raw_title = title_buf.value
            except Exception:
                pass
        else:
            try:
                dec_id = str(int(win_id, 16))
                raw_title = subprocess.check_output(["xdotool", "getwindowname", dec_id], stderr=subprocess.DEVNULL).decode("utf-8").strip()
            except Exception:
                try:
                    out = subprocess.check_output(["wmctrl", "-l"], stderr=subprocess.DEVNULL).decode("utf-8")
                    for line in out.splitlines():
                        parts = line.split(maxsplit=3)
                        if parts and parts[0].lower() == win_id.lower():
                            raw_title = parts[3].strip() if len(parts) >= 4 else ""
                            break
                except:
                    pass
                    
        if not raw_title:
            return "Navegador Atlas"
            
        # Quita la etiqueta «for Testing» que añade la automatización al título.
        title = raw_title
        for word in ["for Testing", "for testing", "For Testing", "for-testing"]:
            title = title.replace(word, "")
            
        title = re.sub(r'[\s\-—|•·]+$', '', title)
        title = re.sub(r'^[\s\-—|•·]+', '', title)
        title = title.strip()
        
        if not title or title.lower() in ["", "nueva pestaña", "new tab", "about:blank"]:
            return "Navegador Atlas"
        return title

    def update_tracking(self):
        try:
            if not self.hud_active:
                if self.isVisible():
                    self.hide()
                return
                
            ctrl = getattr(self, "controller", None)
            if ctrl:
                if not getattr(ctrl, "page", None) or ctrl.page.is_closed():
                    self.target_win_id = None
                    self.target_geom = None
                    if self.isVisible():
                        self.hide()
                    return

            if not self.target_win_id:
                self.target_win_id = self.find_target_window()
                
            if not self.target_win_id:
                self.target_geom = None
                if self.isVisible():
                    self.hide()
                return
                
            if self.target_win_id:
                # Ocultar solo si la ventana está minimizada (no por falta de foco)
                if self.is_window_minimized(self.target_win_id):
                    if self.isVisible():
                        self.hide()
                    return
                else:
                    if not self.isVisible() and self.hud_active:
                        self.show()
                        
                geom = self.get_window_geometry(self.target_win_id)
                if geom:
                    tx, ty, tw, th = geom
                    
                    target_screen = self.get_screen_for_geometry(tx, ty, tw, th)
                    screen_geom = target_screen.geometry()
                    
                    if self.current_screen != target_screen:
                        self.current_screen = target_screen
                        self.hide()
                        if self.windowHandle():
                            self.windowHandle().setScreen(target_screen)
                        self.setGeometry(screen_geom)
                        
                        self.setWindowFlags(
                            Qt.WindowType.FramelessWindowHint | 
                            Qt.WindowType.WindowStaysOnTopHint | 
                            Qt.WindowType.WindowTransparentForInput |
                            Qt.WindowType.Tool |
                            Qt.WindowType.BypassWindowManagerHint
                        )
                        self.show()
                    
                    if geom != self.target_geom:
                        self.target_geom = geom
                        self.update()
                    
                    self.target_title = self.get_window_title(self.target_win_id)
                    
                    self.raise_()
                else:
                    self.target_win_id = None
                    self.target_geom = None
                    self.target_title = "Buscando navegador..."
                    self.update()
            else:
                if self.target_geom is not None:
                    self.target_geom = None
                    self.target_title = "Buscando navegador..."
                    self.update()
        except RuntimeError:
            pass

    def _css_keyframe(self):
        """Calcula el pulso de respiración del aura a 60 FPS.

        Devuelve (border_a, inset_px, inset_a, r, g, b); va del reposo a un pico de energía.
        """
        p = self.phase
        # Interpolación suave (ease-in-out smoothstep)
        t = p * p * (3.0 - 2.0 * p)

        # Variación senoidal pequeña que da sensación de latido.
        micro_jitter = math.sin(p * 20.0 * math.pi) * 0.02
        t = max(0.0, min(1.0, t + micro_jitter))

        if t < 0.5:
            s = t / 0.5
            border_a = int((0.35 + (1.00 - 0.35) * s) * 255)
            inset_px = int(35 + (85 - 35) * s)
            inset_a = int((0.18 + (0.62 - 0.18) * s) * 255)
            r = int(168 + (192 - 168) * s)
            g_ = int(85 + (132 - 85) * s)
            b_ = int(247 + (252 - 247) * s)
        else:
            s = (t - 0.5) / 0.5
            border_a = int((1.00 + (0.85 - 1.00) * s) * 255)
            inset_px = int(85 + (55 - 85) * s)
            inset_a = int((0.62 + (0.34 - 0.62) * s) * 255)
            r = int(192 + (139 - 192) * s)
            g_ = int(132 + (92 - 132) * s)
            b_ = int(252 + (246 - 252) * s)

        r = max(0, min(255, r))
        g_ = max(0, min(255, g_))
        b_ = max(0, min(255, b_))
        
        # Aplicar opacidad general del HUD (fade-in síncrono al iniciar)
        border_a = int(border_a * self.hud_opacity)
        inset_a = int(inset_a * self.hud_opacity)
        
        return border_a, inset_px, inset_a, r, g_, b_

    def check_current_model_reasoning(self) -> bool:
        """Indica si el modelo del rol de navegación soporta razonamiento, para decidir si pintar la
        caja.

        Consulta el rol de navegación, no el modelo global: cada agente tiene su modelo y
        esfuerzo.
        """
        try:
            from core.config import current_model_supports_reasoning
            return current_model_supports_reasoning(role="navigate")
        except Exception:
            return True

    def paintEvent(self, event):
        if not HAS_PYQT:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        
        screen_w = self.width()
        screen_h = self.height()
        
        bx, by, bw, bh = None, None, None, None
        border_a, inset_px, inset_a, r, g, b = self._css_keyframe()
        
        # Solo dibujar aura/borde si tenemos geometría del navegador
        if self.target_geom and self.hud_opacity > 0.0:
            tx, ty, tw, th = self.target_geom
            widget_x = self.geometry().x()
            widget_y = self.geometry().y()
            
            margin = 3
            bx = float(tx - widget_x + margin)
            by = float(ty - widget_y + margin)
            bw = float(tw - (margin * 2))
            bh = float(th - (margin * 2))
            
            # Resplandor interior pulsante.
            painter.save()
            clip_path = QPainterPath()
            clip_path.addRoundedRect(QRectF(bx, by, bw, bh), 8.0, 8.0)
            painter.setClipPath(clip_path)
            
            ir, ig, ib = 139, 92, 246
            depth = min(float(inset_px), bw / 2.0, bh / 2.0)
            
            # Strip superior (emana hacia abajo)
            grad_top = QLinearGradient(0, by, 0, by + depth)
            grad_top.setColorAt(0.00, QColor(ir, ig, ib, inset_a))
            grad_top.setColorAt(0.45, QColor(ir, ig, ib, max(0, inset_a // 5)))
            grad_top.setColorAt(1.00, QColor(ir, ig, ib, 0))
            painter.setBrush(QBrush(grad_top))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRect(QRectF(bx, by, bw, depth))
            
            # Strip inferior (emana hacia arriba)
            grad_bottom = QLinearGradient(0, by + bh, 0, by + bh - depth)
            grad_bottom.setColorAt(0.00, QColor(ir, ig, ib, inset_a))
            grad_bottom.setColorAt(0.45, QColor(ir, ig, ib, max(0, inset_a // 5)))
            grad_bottom.setColorAt(1.00, QColor(ir, ig, ib, 0))
            painter.setBrush(QBrush(grad_bottom))
            painter.drawRect(QRectF(bx, by + bh - depth, bw, depth))
            
            # Strip izquierdo (emana hacia la derecha)
            grad_left = QLinearGradient(bx, 0, bx + depth, 0)
            grad_left.setColorAt(0.00, QColor(ir, ig, ib, inset_a))
            grad_left.setColorAt(0.45, QColor(ir, ig, ib, max(0, inset_a // 5)))
            grad_left.setColorAt(1.00, QColor(ir, ig, ib, 0))
            painter.setBrush(QBrush(grad_left))
            painter.drawRect(QRectF(bx, by, depth, bh))
            
            # Strip derecho (emana hacia la izquierda)
            grad_right = QLinearGradient(bx + bw, 0, bx + bw - depth, 0)
            grad_right.setColorAt(0.00, QColor(ir, ig, ib, inset_a))
            grad_right.setColorAt(0.45, QColor(ir, ig, ib, max(0, inset_a // 5)))
            grad_right.setColorAt(1.00, QColor(ir, ig, ib, 0))
            painter.setBrush(QBrush(grad_right))
            painter.drawRect(QRectF(bx + bw - depth, by, depth, bh))
            
            painter.restore()
            
            # Borde pulsante fino.
            pen_border = QPen(QColor(r, g, b, border_a))
            pen_border.setWidthF(3.0)
            painter.setPen(pen_border)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(bx, by, bw, bh), 8.0, 8.0)
            
            # Esquinas interiores en L, dentro de la ventana del navegador.
            # Se contraen con la respiración para no tapar otras ventanas.
            norm_pulse = (border_a - 89) / (255 - 89) if border_a > 89 else 0.0
            shift = (1.0 - norm_pulse) * 4.0
            
            # Margen interior respecto a la zona cliente del navegador.
            margin_inset = 6.0
            cbx = bx + margin_inset + shift
            cby = by + margin_inset + shift
            cbw = bw - (margin_inset * 2) - (shift * 2)
            cbh = bh - (margin_inset * 2) - (shift * 2)
            
            cyan_neon = QColor(0, 255, 255, int(230 * self.hud_opacity))
            pen_corners = QPen(cyan_neon)
            pen_corners.setWidthF(4.5)
            painter.setPen(pen_corners)
            
            c_len = 35.0
            # Esquina Sup-Izq
            painter.drawLine(QRectF(cbx, cby, c_len, 0.0).topLeft(), QRectF(cbx + c_len, cby, c_len, 0.0).topLeft())
            painter.drawLine(QRectF(cbx, cby, 0.0, c_len).topLeft(), QRectF(cbx, cby + c_len, 0.0, c_len).topLeft())
            # Esquina Sup-Der
            painter.drawLine(QRectF(cbx + cbw, cby, 0.0, 0.0).topLeft(), QRectF(cbx + cbw - c_len, cby, 0.0, 0.0).topLeft())
            painter.drawLine(QRectF(cbx + cbw, cby, 0.0, 0.0).topLeft(), QRectF(cbx + cbw, cby + c_len, 0.0, 0.0).topLeft())
            # Esquina Inf-Izq
            painter.drawLine(QRectF(cbx, cby + cbh, 0.0, 0.0).topLeft(), QRectF(cbx + c_len, cby + cbh, 0.0, 0.0).topLeft())
            painter.drawLine(QRectF(cbx, cby + cbh, 0.0, 0.0).topLeft(), QRectF(cbx, cby + cbh - c_len, 0.0, 0.0).topLeft())
            # Esquina Inf-Der
            painter.drawLine(QRectF(cbx + cbw, cby + cbh, 0.0, 0.0).topLeft(), QRectF(cbx + cbw - c_len, cby + cbh, 0.0, 0.0).topLeft())
            painter.drawLine(QRectF(cbx + cbw, cby + cbh, 0.0, 0.0).topLeft(), QRectF(cbx + cbw, cby + cbh - c_len, 0.0, 0.0).topLeft())
            
            # Sin cabecera: la zona superior queda libre para pestañas, barra de direcciones y
            # botones de ventana. La telemetría va en el pie.
            
            fh = 28.0  # Altura del pie, en píxeles.
            fy = by + bh - fh - 2
            
            painter.setBrush(QBrush(QColor(8, 3, 18, int(205 * self.hud_opacity))))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRect(QRectF(bx + 2, fy, bw - 4, fh))
            
            sep_a = max(0, min(255, int(border_a * 0.45)))
            painter.setPen(QPen(QColor(r, g, b, sep_a), 1.0))
            painter.drawLine(int(bx + 2), int(fy), int(bx + bw - 2), int(fy))
            
            dot_gr = QRadialGradient(bx + 16, fy + fh / 2.0, 10)
            dot_gr.setColorAt(0.0, QColor(0, 255, 255, border_a))
            dot_gr.setColorAt(1.0, QColor(0, 255, 255, 0))
            painter.setBrush(QBrush(dot_gr))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(bx + 6, fy + (fh / 2.0) - 10, 20, 20))
            
            painter.setBrush(QBrush(QColor(0, 255, 255, border_a)))
            painter.drawEllipse(QRectF(bx + 12, fy + (fh / 2.0) - 4, 8, 8))
            
            txt_a = min(255, int(border_a * 0.85))
            painter.setPen(QColor(0, 255, 255, txt_a))
            painter.setFont(QFont("Monospace", 8, QFont.Weight.Bold))
            painter.drawText(QRectF(bx + 32, fy, bw * 0.35, fh), Qt.AlignmentFlag.AlignVCenter, " [SISTEMA ATLAS ")
            
            jitter = math.sin(self.phase * 50.0) * 0.12
            telemetry_text = f"TASA: {60.0 + jitter:.2f} FPS // GPU_ACEL"
            
            sp = 11.0
            spr = QRectF(bx + bw * 0.45 - 16, fy + (fh / 2.0) - 5.5, sp, sp)
            painter.setPen(QPen(QColor(r, g, b, int(28 * self.hud_opacity)), 1.5))
            painter.drawEllipse(spr)
            painter.setPen(QPen(QColor(r, g, b, txt_a), 1.5))
            painter.drawArc(spr, -self.spinner_angle * 16, 100 * 16)
            
            ver_a = max(0, min(255, int(border_a * 0.60)))
            painter.setPen(QColor(r, g, b, ver_a))
            painter.setFont(QFont("Monospace", 7, QFont.Weight.Bold))
            painter.drawText(QRectF(bx + bw * 0.45, fy, bw * 0.18, fh),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             telemetry_text)
            
            if self.thought_active and len(self.displayed_thought) < len(self.target_thought):
                status_text = "PROCESANDO_PENSAMIENTO"
            elif self.thought_active:
                status_text = "CONCIENCIA_ACTIVA"
            else:
                status_text = "MONITOREO_AURA"
                
            win_title_disp = f" {status_text} // [ {self.target_title} ]" if self.target_title else f"RASTREANDO // {status_text} // [ Navegador Atlas ]"
            painter.setPen(QColor(0, 255, 255, max(0, ver_a - 20)))
            painter.drawText(QRectF(bx + bw * 0.63, fy, bw * 0.35, fh),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                             win_title_disp)
        
        if self.thought_active and self.displayed_thought and self.check_current_model_reasoning():
            if bx is not None and bw is not None:
                ref_x = bx
                ref_y = by if by is not None else 50
                ref_w = bw
            else:
                ref_x = 0
                ref_y = 50
                ref_w = screen_w
            tb_w = 345
            tb_h = 200
            
            tb_x = ref_x + ref_w - tb_w - 18
            tb_y = ref_y + 45.0
            
            # Opacidad independiente del navegador: el pensamiento siempre visible.
            t_op = 1.0
            
            tb_ba = max(0, min(255, int(border_a * 0.5) if self.hud_opacity > 0.1 else 180))
            
            painter.setBrush(QBrush(QColor(8, 3, 18, int(222 * t_op))))
            painter.setPen(QPen(QColor(r, g, b, tb_ba), 1.0))
            painter.drawRoundedRect(QRectF(tb_x, tb_y, tb_w, tb_h), 12.0, 12.0)
            
            ih = 32
            painter.setBrush(QBrush(QColor(r, g, b, int(18 * t_op))))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(tb_x + 1, tb_y + 1, tb_w - 2, ih), 11.0, 11.0)
            painter.drawRect(QRectF(tb_x + 1, tb_y + ih - 7, tb_w - 2, 7))
            
            painter.setPen(QPen(QColor(r, g, b, max(0, tb_ba - 20)), 1.0))
            painter.drawLine(int(tb_x + 1), int(tb_y + ih), int(tb_x + tb_w - 2), int(tb_y + ih))
            
            painter.setPen(QColor(0, 255, 255, int(238 * t_op)))
            painter.setFont(QFont("Monospace", 8, QFont.Weight.Bold))
            painter.drawText(QRectF(tb_x + 12, tb_y, tb_w - 42, ih), Qt.AlignmentFlag.AlignVCenter, "ATLAS")
            
            sp2 = 11.0
            spr2 = QRectF(tb_x + tb_w - 18, tb_y + 11, sp2, sp2)
            painter.setPen(QPen(QColor(0, 255, 255, int(26 * t_op)), 1.0))
            painter.drawEllipse(spr2)
            painter.setPen(QPen(QColor(0, 255, 255, int(208 * t_op)), 1.0))
            painter.drawArc(spr2, -(self.spinner_angle + 120) * 16, 100 * 16)
            
            painter.setPen(QColor(230, 215, 255, int(248 * t_op)))
            fb = QFont("Monospace", 8)
            fb.setStyleHint(QFont.StyleHint.Monospace)
            painter.setFont(fb)
            cur = "▮" if self.show_cursor else " "
            
            # Dejar 50px inferiores libres en la tarjeta para el osciloscopio
            text_rect = QRectF(tb_x + 12, tb_y + ih + 10, tb_w - 24, tb_h - ih - 50)
            painter.drawText(
                text_rect,
                Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                self.displayed_thought + cur
            )
            
            wave_path = QPainterPath()
            wave_y_center = tb_y + tb_h - 22.0
            wave_path.moveTo(tb_x + 14, wave_y_center)
            
            wave_width = tb_w - 28
            points = 50
            step = wave_width / points
            
            act = self.neural_activity
            freq = 0.05 + (0.13 * act)
            amp = 4.0 + (7.0 * act)
            speed_val = self.spinner_angle * (0.02 + (0.06 * act))
            
            for i in range(points + 1):
                px = tb_x + 14 + i * step
                py = wave_y_center + math.sin(i * freq + speed_val) * amp + math.sin(i * freq * 2.3 - speed_val * 1.5) * (amp * 0.35)
                wave_path.lineTo(px, py)
                
            alpha_wave = int((70 + 70 * act) * t_op)
            pen_wave = QPen(QColor(0, 255, 255, alpha_wave))
            pen_wave.setWidthF(1.8)
            painter.setPen(pen_wave)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(wave_path)
            
            painter.setPen(QPen(QColor(0, 255, 255, int(25 * t_op)), 1.0))
            painter.drawLine(int(tb_x + 14), int(wave_y_center), int(tb_x + tb_w - 14), int(wave_y_center))


def launch_test_browser():
    import asyncio
    async def run():
        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                print("🌐 [Navegador de Pruebas] Lanzando Chromium Playwright...")
                args = [
                    "--window-position=100,100",
                    "--window-size=1000,700",
                    "--app=https://www.youtube.com"
                ]
                if sys.platform != 'win32':
                    args.append("--ozone-platform=x11")
                browser = await p.chromium.launch(
                    headless=False,
                    args=args
                )
                page = await browser.new_page()
                await page.goto("https://www.youtube.com")
                
                while len(browser.contexts) > 0:
                    await asyncio.sleep(0.5)
                print("🌐 [Navegador de Pruebas] Cerrado.")
        except Exception as e:
            print(f"❌ Error al iniciar Playwright: {e}")

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(run())


def start_standalone_demo(overlay):
    demo_thoughts = [
        "🌐 [Aura Viva de Atlas] Buscando navegador web y sincronizando acoplamiento físico...",
        "🔍 [Atlas] Analizando los elementos interactivos en el visor central de pantalla...",
        "🧠 [Atlas] Procesando heurística de navegación y calculando la ruta de clics óptima...",
        "✨ [Atlas] Accionando clic en elemento objetivo. Acción y telemetría finalizadas con éxito."
    ]
    
    def demo_loop():
        time.sleep(2.5)
        idx = 0
        while idx < len(demo_thoughts):
            overlay.thought_signal.emit(demo_thoughts[idx])
            idx += 1
            time.sleep(7.5)
            
    t = threading.Thread(target=demo_loop, daemon=True)
    t.start()


def main():
    if not HAS_PYQT:
        print("❌ Error: No se encontró PyQt6 instalado en tu sistema.")
        sys.exit(1)
        
    standalone = "--test" in sys.argv or sys.stdin.isatty()
    
    print("\n=======================================================")
    print("🌌 OVERLAY ATLAS NATIVE AURA VIVA A 60 FPS")
    print("=======================================================")
    print(f"🤖 MODO: {'STANDALONE (DEMO)' if standalone else 'PRODUCCIÓN (COMUNICACIÓN IPC)'}")
    print("=======================================================\n")
    
    if standalone:
        t = threading.Thread(target=launch_test_browser, daemon=True)
        t.start()
    
    app = QApplication(sys.argv)
    overlay = TrackingHUDOverlay()
    overlay.show()
    
    if standalone:
        start_standalone_demo(overlay)
        
    try:
        sys.exit(app.exec())
    except KeyboardInterrupt:
        print("\n👋 Cerrando overlay de Atlas...")

if __name__ == "__main__":
    main()
