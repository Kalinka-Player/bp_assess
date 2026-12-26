// Submit raw stereo frames without aplay's last-period zero padding.
#include <alsa/asoundlib.h>
#include <unistd.h>

static void check(int result)
{
    if (result < 0) {
        fprintf(stderr, "%s\n", snd_strerror(result));
        exit(1);
    }
}

int main(int argc, char **argv)
{
    if (argc != 4)
        return 2;
    snd_pcm_t *pcm;
    check(snd_pcm_open(&pcm, "bp_assess", SND_PCM_STREAM_PLAYBACK, 0));
    if (getenv("CHECK_EXCLUSIVE")) {
        if (snd_pcm_type(pcm) != SND_PCM_TYPE_HW)
            return 3;
        snd_pcm_t *other;
        check(snd_pcm_open(&other, "null", SND_PCM_STREAM_PLAYBACK, 0));
        if (snd_pcm_type(other) == SND_PCM_TYPE_HW)
            return 4;
        snd_pcm_close(other);
    }
    int mmap = !strcmp(argv[3], "mmap");
    check(snd_pcm_set_params(pcm, snd_pcm_format_value(argv[1]),
                             mmap ? SND_PCM_ACCESS_MMAP_INTERLEAVED
                                  : SND_PCM_ACCESS_RW_INTERLEAVED,
                             2, atoi(argv[2]), 1, 100000));
    unsigned char input[16384];
    size_t stride = snd_pcm_frames_to_bytes(pcm, 1);
    size_t count;
    while ((count = fread(input, stride, sizeof(input) / stride, stdin))) {
        size_t offset = 0;
        while (offset < count) {
            void *at = input + offset * stride;
            int n = mmap ? snd_pcm_mmap_writei(pcm, at, count - offset)
                         : snd_pcm_writei(pcm, at, count - offset);
            check(n);
            offset += n;
        }
        if (!strcmp(argv[3], "xrun")) {
            if (snd_pcm_state(pcm) == SND_PCM_STATE_PREPARED)
                check(snd_pcm_start(pcm));
            usleep(200000);
            snd_pcm_avail_update(pcm);
            break;
        }
    }
    if (!strcmp(argv[3], "drop") || !strcmp(argv[3], "xrun"))
        check(snd_pcm_drop(pcm));
    else
        check(snd_pcm_drain(pcm));
    check(snd_pcm_close(pcm));
}
