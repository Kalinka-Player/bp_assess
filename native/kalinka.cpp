// Optional offline driver for a locally built Kalinka native audio engine.
#include "AudioPlayer.h"
#include "StreamState.h"

#include <chrono>
#include <filesystem>
#include <iostream>
#include <thread>

int main(int argc, char **argv)
try {
    if (argc < 3 || argc > 4) {
        std::cerr << "Usage: kalinka-probe DSD_MODE FILE [FILE]\n";
        return 2;
    }
    AudioPlayer player({{"output.alsa.device", "bp_assess"}, {"output.dsd_mode", argv[1]}});
    for (int i = 2; i < argc; ++i) {
        const auto path = std::filesystem::absolute(argv[i]);
        const auto ext = path.extension();
        const auto format = ext == ".wav" ? FormatWav : ext == ".dsf" ? FormatDsd : FormatFlac;
        player.append(i, "file://" + path.string(), format);
    }
    using namespace std::chrono_literals;
    const auto end = std::chrono::steady_clock::now() + 30s;
    while (std::chrono::steady_clock::now() < end) {
        const auto state = player.getState();
        if (state.state == AudioGraphNodeState::ERROR) {
            if (state.error)
                std::cerr << state.error->message << '\n';
            return 1;
        }
        if (state.state == AudioGraphNodeState::FINISHED)
            return 0;
        std::this_thread::sleep_for(10ms);
    }
    std::cerr << "Kalinka did not finish in 30 seconds\n";
    return 1;
} catch (const std::exception &e) {
    std::cerr << e.what() << '\n';
    return 1;
}
