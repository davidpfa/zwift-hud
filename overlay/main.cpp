#include <LayerShellQt/Window>

#include <QAction>
#include <QActionGroup>
#include <QApplication>
#include <QCommandLineOption>
#include <QCommandLineParser>
#include <QDesktopServices>
#include <QGuiApplication>
#include <QIcon>
#include <QJsonDocument>
#include <QJsonObject>
#include <QMenu>
#include <QNetworkAccessManager>
#include <QNetworkReply>
#include <QNetworkRequest>
#include <QPainter>
#include <QPixmap>
#include <QPointer>
#include <QRegion>
#include <QScreen>
#include <QShowEvent>
#include <QSocketNotifier>
#include <QSystemTrayIcon>
#include <QTimer>
#include <QUrl>
#include <QWebEnginePage>
#include <QWebEngineSettings>
#include <QWebEngineView>
#include <QWindow>

#include <algorithm>
#include <cmath>
#include <csignal>
#include <sys/socket.h>
#include <unistd.h>

static int g_sigFd[2] = {-1, -1};

static void sigUsr1Handler(int) {
    char b = 1;
    if (g_sigFd[0] >= 0) {
        [[maybe_unused]] ssize_t _ = ::write(g_sigFd[0], &b, sizeof(b));
    }
}

static QIcon makeTrayIcon() {
    QPixmap pm(64, 64);
    pm.fill(Qt::transparent);
    QPainter p(&pm);
    p.setRenderHint(QPainter::Antialiasing, true);
    p.setBrush(QColor(255, 106, 26));
    p.setPen(Qt::NoPen);
    p.drawRoundedRect(4, 4, 56, 56, 14, 14);
    p.setPen(QPen(Qt::white, 6, Qt::SolidLine, Qt::RoundCap, Qt::RoundJoin));
    p.drawLine(18, 20, 46, 20);
    p.drawLine(46, 20, 18, 44);
    p.drawLine(18, 44, 46, 44);
    return QIcon(pm);
}

class HudOverlay : public QWebEngineView {
public:
    HudOverlay(const QUrl &overlayUrl, const QUrl &apiBase, const QString &screenName)
        : m_overlayUrl(overlayUrl), m_apiBase(apiBase) {
        setWindowTitle(QStringLiteral("Zwift HUD Overlay"));
        setWindowFlags(Qt::FramelessWindowHint | Qt::WindowStaysOnTopHint | Qt::Tool);
        setAttribute(Qt::WA_TranslucentBackground, true);
        setAttribute(Qt::WA_ShowWithoutActivating, true);
        setStyleSheet(QStringLiteral("background: transparent;"));

        page()->setBackgroundColor(Qt::transparent);
        settings()->setAttribute(QWebEngineSettings::LocalContentCanAccessRemoteUrls, true);
        settings()->setAttribute(QWebEngineSettings::ShowScrollBars, false);

        QScreen *targetScreen = QGuiApplication::primaryScreen();
        if (!screenName.isEmpty()) {
            for (QScreen *s : QGuiApplication::screens()) {
                if (s->name().compare(screenName, Qt::CaseInsensitive) == 0) {
                    targetScreen = s;
                    break;
                }
            }
        }

        // Materialize QWindow before configuring LayerShellQt
        winId();

        configureLayerShell(targetScreen);

        if (targetScreen) {
            applyScreenGeometry(targetScreen);
        }

        applyEditMode(false, false);
        load(m_overlayUrl);
        setupTray();
        setupSync();
    }

    LayerShellQt::Window *layerWindow() const {
        if (!windowHandle() || QGuiApplication::platformName() != QStringLiteral("wayland")) {
            return nullptr;
        }
        return LayerShellQt::Window::get(windowHandle());
    }

    void configureLayerShell(QScreen *scr) {
        auto *lw = layerWindow();
        if (!lw) {
            return;
        }
        lw->setLayer(LayerShellQt::Window::LayerOverlay);
        lw->setAnchors(
            LayerShellQt::Window::Anchors(
                LayerShellQt::Window::AnchorTop |
                LayerShellQt::Window::AnchorBottom |
                LayerShellQt::Window::AnchorLeft |
                LayerShellQt::Window::AnchorRight));
        lw->setExclusiveZone(-1);
        lw->setActivateOnShow(false);
        lw->setKeyboardInteractivity(LayerShellQt::Window::KeyboardInteractivityNone);
        lw->setScope(QStringLiteral("zwift-hud-overlay"));
        if (scr) {
            lw->setScreen(scr);
        }
        lw->setDesiredSize(QSize(0, 0));
    }

    void applyScreenGeometry(QScreen *scr) {
        if (!scr) {
            return;
        }
        if (m_screenConn) {
            disconnect(m_screenConn);
        }
        m_screen = scr;
        QPointer<QScreen> safeScr(scr);
        m_screenConn = connect(scr, &QScreen::geometryChanged, this, [this, safeScr](const QRect &) {
            if (safeScr) {
                applyScreenGeometry(safeScr);
            }
        });

        const QRect geom = scr->geometry();
        const QSize sz = geom.size();

        if (layerWindow()) {
            configureLayerShell(scr);
        } else {
            move(geom.topLeft());
        }

        // Force QWebEngineView to match the full monitor size instead of 800x600 default
        setMinimumSize(sz);
        setMaximumSize(sz);
        resize(sz);
        if (windowHandle()) {
            windowHandle()->resize(sz);
        }
        applyZoom();
    }

    void applyZoom() {
        QSize sz = m_screen ? m_screen->geometry().size() : size();
        double baseZoom = std::clamp(static_cast<double>(sz.height()) / 1080.0, 0.85, 2.0);
        setZoomFactor(baseZoom * m_hudScale);
    }

    void applyEditMode(bool edit, bool pushToWeb = true) {
        m_editMode = edit;
        setAttribute(Qt::WA_TransparentForMouseEvents, !edit);
        if (windowHandle() && QGuiApplication::platformName() == QStringLiteral("wayland")) {
            windowHandle()->setMask(edit ? QRegion() : QRegion(0, 0, 1, 1));
        }
        if (pushToWeb) {
            page()->runJavaScript(
                edit ? QStringLiteral("window.setOverlayEditMode && window.setOverlayEditMode(true);")
                     : QStringLiteral("window.setOverlayEditMode && window.setOverlayEditMode(false);"));
        }
        if (m_toggleEditAction) {
            m_toggleEditAction->setText(
                edit ? QStringLiteral("Lock Overlay (Click-Through)")
                     : QStringLiteral("Unlock / Edit Layout"));
        }
    }

    void toggleEditViaServer() {
        postEditState(!m_editMode);
    }

protected:
    void showEvent(QShowEvent *ev) override {
        QWebEngineView::showEvent(ev);
        QPointer<HudOverlay> self(this);
        QTimer::singleShot(0, this, [self]() {
            if (!self) {
                return;
            }
            if (self->windowHandle() && QGuiApplication::platformName() == QStringLiteral("wayland")) {
                self->windowHandle()->setMask(self->m_editMode ? QRegion() : QRegion(0, 0, 1, 1));
            }
        });
    }

private:
    void postEditState(bool edit) {
        QUrl url = m_apiBase;
        url.setPath(QStringLiteral("/api/overlay/edit"));
        QNetworkRequest req(url);
        req.setHeader(QNetworkRequest::ContentTypeHeader, QStringLiteral("application/json"));
        QJsonObject obj;
        obj.insert(QStringLiteral("edit"), edit);
        auto *reply = m_nam.post(req, QJsonDocument(obj).toJson(QJsonDocument::Compact));
        connect(reply, &QNetworkReply::finished, this, [this, reply, edit]() {
            if (reply->error() == QNetworkReply::NoError) {
                applyEditMode(edit, true);
            }
            reply->deleteLater();
        });
    }

    void pollEditState() {
        if (m_pollInflight) {
            return;
        }
        m_pollInflight = true;
        QUrl url = m_apiBase;
        url.setPath(QStringLiteral("/api/overlay/edit"));
        QNetworkRequest req(url);
        auto *reply = m_nam.get(req);
        connect(reply, &QNetworkReply::finished, this, [this, reply]() {
            m_pollInflight = false;
            if (reply->error() == QNetworkReply::NoError) {
                const auto doc = QJsonDocument::fromJson(reply->readAll());
                if (doc.isObject()) {
                    const auto obj = doc.object();
                    if (obj.contains(QStringLiteral("edit"))) {
                        const bool serverEdit = obj.value(QStringLiteral("edit")).toBool(false);
                        if (serverEdit != m_editMode) {
                            applyEditMode(serverEdit, true);
                        }
                    }
                    if (obj.contains(QStringLiteral("hud_scale"))) {
                        const double sc = std::clamp(obj.value(QStringLiteral("hud_scale")).toDouble(1.0), 0.6, 2.5);
                        if (std::abs(sc - m_hudScale) > 0.005) {
                            m_hudScale = sc;
                            applyZoom();
                        }
                    }
                }
            }
            reply->deleteLater();
        });
    }

    void rebuildMonitorMenu(QMenu *monMenu) {
        monMenu->clear();
        auto *grp = new QActionGroup(monMenu);
        grp->setExclusive(true);
        for (QScreen *s : QGuiApplication::screens()) {
            const QSize sz = s->geometry().size();
            const QString label = QStringLiteral("%1 (%2x%3)").arg(s->name()).arg(sz.width()).arg(sz.height());
            QAction *act = monMenu->addAction(label);
            act->setCheckable(true);
            act->setChecked(s == m_screen);
            grp->addAction(act);
            connect(act, &QAction::triggered, this, [this, s]() {
                if (s == m_screen) {
                    return;
                }
                const bool wasVisible = isVisible();
                if (wasVisible) {
                    hide();
                }
                applyScreenGeometry(s);
                if (wasVisible) {
                    show();
                    applyEditMode(m_editMode, true);
                }
            });
        }
    }

    void setupTray() {
        auto *menu = new QMenu(this);
        m_toggleEditAction = menu->addAction(QStringLiteral("Unlock / Edit Layout"));
        connect(m_toggleEditAction, &QAction::triggered, this, [this]() {
            toggleEditViaServer();
        });

        auto *monMenu = menu->addMenu(QStringLiteral("Monitor"));
        connect(monMenu, &QMenu::aboutToShow, this, [this, monMenu]() {
            rebuildMonitorMenu(monMenu);
        });
        rebuildMonitorMenu(monMenu);

        auto *visAction = menu->addAction(QStringLiteral("Hide Overlay"));
        connect(visAction, &QAction::triggered, this, [this, visAction]() {
            if (isVisible()) {
                hide();
                visAction->setText(QStringLiteral("Show Overlay"));
            } else {
                show();
                applyEditMode(m_editMode, true);
                visAction->setText(QStringLiteral("Hide Overlay"));
            }
        });

        auto *dashAction = menu->addAction(QStringLiteral("Open Browser Dashboard"));
        connect(dashAction, &QAction::triggered, this, [this]() {
            QDesktopServices::openUrl(m_apiBase);
        });

        menu->addSeparator();
        auto *quitAction = menu->addAction(QStringLiteral("Quit Overlay"));
        connect(quitAction, &QAction::triggered, qApp, &QApplication::quit);

        m_tray = new QSystemTrayIcon(makeTrayIcon(), this);
        m_tray->setToolTip(QStringLiteral("Zwift HUD Overlay"));
        m_tray->setContextMenu(menu);
        connect(m_tray, &QSystemTrayIcon::activated, this, [this](QSystemTrayIcon::ActivationReason reason) {
            if (reason == QSystemTrayIcon::Trigger) {
                toggleEditViaServer();
            }
        });
        m_tray->show();
    }

    void setupSync() {
        auto *timer = new QTimer(this);
        timer->setInterval(600);
        connect(timer, &QTimer::timeout, this, &HudOverlay::pollEditState);
        timer->start();

        if (::socketpair(AF_UNIX, SOCK_STREAM, 0, g_sigFd) == 0) {
            std::signal(SIGUSR1, sigUsr1Handler);
            auto *sn = new QSocketNotifier(g_sigFd[1], QSocketNotifier::Read, this);
            connect(sn, &QSocketNotifier::activated, this, [this]() {
                char buf[32];
                [[maybe_unused]] ssize_t _ = ::read(g_sigFd[1], buf, sizeof(buf));
                toggleEditViaServer();
            });
        }
    }

    QUrl m_overlayUrl;
    QUrl m_apiBase;
    QPointer<QScreen> m_screen;
    QMetaObject::Connection m_screenConn;
    QSystemTrayIcon *m_tray = nullptr;
    QAction *m_toggleEditAction = nullptr;
    QNetworkAccessManager m_nam;
    double m_hudScale = 1.0;
    bool m_editMode = false;
    bool m_pollInflight = false;
};

int main(int argc, char *argv[]) {
    QApplication app(argc, argv);
    app.setApplicationName(QStringLiteral("zwift-hud-overlay"));
    app.setQuitOnLastWindowClosed(false);

    QCommandLineParser parser;
    parser.addHelpOption();
    QCommandLineOption urlOpt(
        QStringLiteral("url"),
        QStringLiteral("Overlay URL"),
        QStringLiteral("url"),
        QStringLiteral("http://127.0.0.1:1080/overlay"));
    QCommandLineOption apiOpt(
        QStringLiteral("api"),
        QStringLiteral("Backend base URL"),
        QStringLiteral("api"),
        QStringLiteral(""));
    QCommandLineOption screenOpt(
        QStringLiteral("screen"),
        QStringLiteral("Monitor output name (e.g. DP-1, DP-2)"),
        QStringLiteral("screen"),
        QStringLiteral(""));
    parser.addOption(urlOpt);
    parser.addOption(apiOpt);
    parser.addOption(screenOpt);
    parser.process(app);

    const QUrl overlayUrl(parser.value(urlOpt));
    QUrl apiBase = parser.value(apiOpt).isEmpty() ? overlayUrl : QUrl(parser.value(apiOpt));
    if (parser.value(apiOpt).isEmpty()) {
        apiBase.setPath(QStringLiteral("/"));
        apiBase.setQuery(QString());
    }

    HudOverlay overlay(overlayUrl, apiBase, parser.value(screenOpt));
    overlay.show();
    return app.exec();
}
