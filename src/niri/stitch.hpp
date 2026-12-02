#pragma once

#include "ui/scroll_stitcher.hpp"
#include <QFile>
#include <cstdio>

namespace hyprcapture::niri {
// stdin contains tightly packed RGBA viewports of a single, fixed size.
// Only publish a PNG after the producer closes stdin on a frame boundary.
inline int stitch(const QSize& size) {
    const auto pixels = qint64(size.width()) * size.height();
    if (size.width() < 64 || size.height() < 96 || pixels > 32LL * 1024 * 1024)
        return 2;
    ui::ScrollStitcher stitcher;
    for (;;) {
        QImage frame(size, QImage::Format_RGBA8888);
        if (frame.isNull()) return 2;
        const auto read = std::fread(frame.bits(), 1, frame.sizeInBytes(), stdin);
        if (!read && std::feof(stdin)) break;
        if (read != size_t(frame.sizeInBytes())) return 2;
        stitcher.append(frame);
    }
    QFile output;
    if (stitcher.empty() || !output.open(stdout, QIODevice::WriteOnly)) return 2;
    return stitcher.image().save(&output, "PNG") ? 0 : 2;
}
}
