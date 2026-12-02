#pragma once

#include "shared/protocol.hpp"
#include "ui/clipboard_utils.hpp"

#include <QApplication>
#include <QPalette>
#include <QDir>
#include <QDeadlineTimer>
#include <QFile>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLocalSocket>

namespace hyprcapture::niri {

// Both the overlay and its detached countdown send the same recording request.
inline QString dispatch(const QString& action, const QString& path = {}) {
    QJsonObject command{{"action", action}};
    if (!path.isEmpty()) {
        QFile file(path);
        if (!ui::isPrivateRuntimeFile(path, 64 * 1024) || !file.open(QIODevice::ReadOnly))
            return QStringLiteral("Invalid recording request");
        const auto bytes = file.readAll();
        const auto request = decodeRecordingRequestJson(bytes.toStdString());
        if (!request) return QStringLiteral("Invalid recording settings");
        const auto& defaults = request->defaults;
        const auto directory = expandUserPath(defaults.recordSaveDir);
        const auto name = makeTimestampedFilename(defaults.recordFilenameTemplate);
        command["output"] = QDir(QString::fromStdString(directory.string())).filePath(QString::fromStdString(name));
        const auto bg = defaults.windowBackground;
        const QColor background = bg == WindowBackground::White ? Qt::white : bg == WindowBackground::Black ?
            Qt::black : QApplication::palette().color(QPalette::Window);
        command["background"] = background.name();
        command["request"] = QJsonDocument::fromJson(bytes).object();
    }

    QLocalSocket channel;
    channel.connectToServer(qEnvironmentVariable("HYPRCAPTURE_NIRI_CONTROL"));
    if (!channel.waitForConnected(1000)) return channel.errorString();
    channel.write(QJsonDocument(command).toJson(QJsonDocument::Compact) + '\n');
    if (channel.bytesToWrite() && !channel.waitForBytesWritten(1000)) return channel.errorString();
    QDeadlineTimer deadline(15000);
    while (!channel.canReadLine()) {
        if (deadline.hasExpired() || !channel.waitForReadyRead(int(deadline.remainingTime())))
            return QStringLiteral("No response from the Niri recording service");
    }
    const auto reply = channel.readLine().trimmed();
    if (reply != "ok") return reply.isEmpty() ? QStringLiteral("Niri capture failed") : QString::fromUtf8(reply);
    if (!path.isEmpty()) QFile::remove(path);
    return {};
}
}
