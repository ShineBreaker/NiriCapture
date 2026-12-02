#pragma once

// LayerShellQt 6.5 follows QWindow::screen() by default. Newer releases
// also accept an explicit output for the layer surface.
namespace hyprcapture::ui {
template<class Layer, class Screen>
void setLayerScreen(Layer* layer, Screen* screen) {
    if constexpr (requires { layer->setScreen(screen); })
        layer->setScreen(screen);
}
}
