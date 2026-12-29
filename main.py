import sys
import random
import time
from PIL import Image
import mss

from PyQt6 import QtCore, QtWidgets, QtGui
from PyQt6.QtOpenGLWidgets import QOpenGLWidget

# Delay OpenGL imports until runtime, use module-qualified access
try:
    from OpenGL import GL  # type: ignore
    from OpenGL import GLU  # type: ignore
except Exception:  # pragma: no cover - runtime dependent
    GL = None  # type: ignore
    GLU = None  # type: ignore

# Configuration
CUBE_SIZE = 150  # pixels (size of cube bounding box)
ALPHA = 0.6  # cube transparency
SAMPLE_SCALE = 0.2  # fraction for downscale sampling for speed
SAMPLE_OFFSET = 0  # sample at cube center

class OverlayWindow(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Rotating Cube Overlay')
        # Make window frameless, always on top, transparent and cover primary screen
        self.setWindowFlag(QtCore.Qt.WindowType.FramelessWindowHint)
        self.setWindowFlag(QtCore.Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_NoSystemBackground)

        # Use primary screen geometry to confine cube to one screen
        desktop = QtGui.QGuiApplication.primaryScreen().geometry()

        # store geometry for child widgets
        self.virtual_geom = desktop
        self.setGeometry(desktop)

        # Create OpenGL widget inside this transparent widget
        self.gl_widget = CubeGLWidget(self)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.gl_widget)

        # Pass full geometry to GL widget
        self.gl_widget.setGeometry(self.rect())

        # Show
        self.show()

class CubeGLWidget(QOpenGLWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_AlwaysStackOnTop)

        # Movement state
        # Use parent's virtual geometry when available so we know offsets
        if parent is not None and hasattr(parent, 'virtual_geom'):
            geom = parent.virtual_geom
        else:
            geom = QtGui.QGuiApplication.primaryScreen().virtualGeometry()
        self.vw = geom.width()
        self.vh = geom.height()
        self.vx_offset = geom.left()
        self.vy_offset = geom.top()

        # start position at random within virtual desktop
        self.x = random.uniform(0, self.vw - CUBE_SIZE)
        self.y = random.uniform(0, self.vh - CUBE_SIZE)
        self.vx = random.uniform(-300, 300)  # pixels per second
        self.vy = random.uniform(-300, 300)

        # rotation angles and velocities
        self.rx = random.uniform(0, 360)
        self.ry = random.uniform(0, 360)
        self.rz = random.uniform(0, 360)
        self.vrx = random.uniform(-90, 90)  # deg per second
        self.vry = random.uniform(-90, 90)
        self.vrz = random.uniform(-90, 90)

        self.last_time = time.time()

        # screen capture
        self.sct = mss.mss()

        # start timer
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(16)  # ~60 FPS

    def initializeGL(self):
        # Ensure OpenGL modules are available at runtime (lazy import)
        global GL, GLU
        if GL is None or GLU is None:
            try:
                from OpenGL import GL as _GL  # type: ignore
                from OpenGL import GLU as _GLU  # type: ignore
                GL = _GL
                GLU = _GLU
            except Exception as e:  # pragma: no cover - runtime dependent
                print(f"Failed to import OpenGL: {e}", file=sys.stderr)
                return

        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glClearColor(0, 0, 0, 0)

    def resizeGL(self, w, h):
        if GL is None or GLU is None:
            return
        GL.glViewport(0, 0, w, h)
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glLoadIdentity()
        # perspective projection
        GLU.gluPerspective(45.0, w / max(h, 1), 0.1, 1000.0)
        GL.glMatrixMode(GL.GL_MODELVIEW)

    def paintGL(self):
        if GL is None:
            return
        GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
        GL.glLoadIdentity()

        # place camera
        # move back so cube fits
        GL.glTranslatef(0.0, 0.0, -500.0)

        # convert screen position to centered OpenGL coords
        # We'll draw cube centered at (cx, cy) in widget coords
        w, h = self.width(), self.height()
        cx = (self.x + CUBE_SIZE / 2) - w / 2
        cy = -(self.y + CUBE_SIZE / 2 - h / 2)
        GL.glTranslatef(cx, cy, 0)

        GL.glRotatef(self.rx, 1, 0, 0)
        GL.glRotatef(self.ry, 0, 1, 0)
        GL.glRotatef(self.rz, 0, 0, 1)

        size = CUBE_SIZE / 2

        # sample screen color under cube center and invert
        samp_color = self.sample_screen_color(int(self.x + CUBE_SIZE / 2), int(self.y + CUBE_SIZE / 2))
        inv = (1.0 - samp_color[0], 1.0 - samp_color[1], 1.0 - samp_color[2])
        GL.glColor4f(inv[0], inv[1], inv[2], ALPHA)

        self.draw_cube(size)

    def draw_cube(self, s):
        # Define 8 vertices
        verts = [
            (-s, -s, -s),
            ( s, -s, -s),
            ( s,  s, -s),
            (-s,  s, -s),
            (-s, -s,  s),
            ( s, -s,  s),
            ( s,  s,  s),
            (-s,  s,  s),
        ]
        faces = [
            (0,1,2,3),
            (4,5,6,7),
            (0,1,5,4),
            (2,3,7,6),
            (0,3,7,4),
            (1,2,6,5),
        ]
        if GL is None:
            return
        GL.glBegin(GL.GL_QUADS)
        for face in faces:
            for idx in face:
                GL.glVertex3f(*verts[idx])
        GL.glEnd()

    def sample_screen_color(self, sx, sy):
        # sx, sy are in virtual desktop coordinates (origin top-left of virtual desktop)
        # mss uses top-left origin across monitors; map directly
        try:
            # sample small region and average
            half = max(1, int(CUBE_SIZE * SAMPLE_SCALE))
            # Coordinates for mss are global; add virtual desktop offsets
            left = max(0, sx + self.vx_offset - half)
            top = max(0, sy + self.vy_offset - half)
            width = max(1, min(half * 2, self.vw - left))
            height = max(1, min(half * 2, self.vh - top))
            monitor = {
                'left': left,
                'top': top,
                'width': width,
                'height': height,
            }
            img = self.sct.grab(monitor)
            im = Image.frombytes('RGB', img.size, img.rgb)
            im = im.resize((1,1))
            r, g, b = im.getpixel((0,0))
            return (r/255.0, g/255.0, b/255.0)
        except Exception as e:
            # fallback to white
            return (1.0, 1.0, 1.0)

    def tick(self):
        now = time.time()
        dt = now - self.last_time
        self.last_time = now

        # update position
        self.x += self.vx * dt
        self.y += self.vy * dt

        bounced = False
        # bounce off edges of virtual desktop
        if self.x <= 0:
            self.x = 0
            self.vx = abs(self.vx)
            bounced = True
        if self.x + CUBE_SIZE >= self.vw:
            self.x = self.vw - CUBE_SIZE
            self.vx = -abs(self.vx)
            bounced = True
        if self.y <= 0:
            self.y = 0
            self.vy = abs(self.vy)
            bounced = True
        if self.y + CUBE_SIZE >= self.vh:
            self.y = self.vh - CUBE_SIZE
            self.vy = -abs(self.vy)
            bounced = True

        # detect corner hit (both x and y bounced)
        if bounced:
            # reverse rotation directions
            self.vrx *= -1
            self.vry *= -1
            self.vrz *= -1

        # update rotations
        self.rx += self.vrx * dt
        self.ry += self.vry * dt
        self.rz += self.vrz * dt

        # repaint
        self.update()


def main():
    app = QtWidgets.QApplication(sys.argv)
    # In Qt6, High DPI is enabled by default; these attributes may not exist.
    for attr_name in ("AA_UseHighDpiPixmaps", "AA_EnableHighDpiScaling"):
        try:
            attr = getattr(QtCore.Qt.ApplicationAttribute, attr_name)
            app.setAttribute(attr)
        except AttributeError:
            pass
    window = OverlayWindow()
    sys.exit(app.exec())

if __name__ == '__main__':
    main()
