// ALSA playback ioplug. One file per uninterrupted run, even on a reused PCM.
#define _GNU_SOURCE
#include <alsa/asoundlib.h>
#include <alsa/pcm_external.h>
#include <fcntl.h>
#include <limits.h>
#include <stdint.h>
#include <sys/timerfd.h>
#include <unistd.h>

extern void bpassess_register(snd_pcm_t *, int) __attribute__((weak));

enum { HEADER = 256 };
struct sink {
    snd_pcm_ioplug_t io;
    int fd, timer;
    char directory[PATH_MAX], path[PATH_MAX];
    uint64_t start_ns, written;
    int xrun, failed;
};

static uint64_t now_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static uint64_t elapsed(struct sink *s)
{
    if (!s->start_ns)
        return 0;
    uint64_t ns = now_ns() - s->start_ns;
    return (ns / 1000000000) * s->io.rate + (ns % 1000000000) * s->io.rate / 1000000000;
}

static int begin(snd_pcm_ioplug_t *io)
{
    struct sink *s = io->private_data;
    s->start_ns = now_ns();
    return 0;
}

static size_t stride(snd_pcm_ioplug_t *io)
{
    return io->channels * (snd_pcm_format_physical_width(io->format) / 8);
}

// The clock consumes the submitted frames. A stop discards the unplayed tail.
// Keep incomplete files under .part, so a crashed writer cannot pass a test.
static int finish(snd_pcm_ioplug_t *io)
{
    struct sink *s = io->private_data;
    uint64_t played = elapsed(s);
    if (played > s->written)
        played = s->written;
    int err = s->failed;
    if (s->fd >= 0) {
        char header[HEADER];
        int size = snprintf(header, sizeof(header),
                            "{\"version\":1,\"rate\":%u,\"format\":\"%s\",\"channels\":%u,"
                            "\"frames\":%llu,\"dropped\":%llu,\"xrun\":%d}",
                            io->rate, snd_pcm_format_name(io->format), io->channels,
                            (unsigned long long)played,
                            (unsigned long long)(s->written - played), s->xrun);
        if (size < 0 || size >= HEADER) {
            err = -EOVERFLOW;
        } else {
            memset(header + size, ' ', HEADER - size);
            header[HEADER - 1] = '\n';
            if (ftruncate(s->fd, HEADER + played * stride(io)) ||
                pwrite(s->fd, header, HEADER, 0) != HEADER)
                err = -EIO;
        }
        if (close(s->fd))
            err = -errno;
        s->fd = -1;
        if (!err) {
            char final[PATH_MAX];
            strcpy(final, s->path);
            strcpy(final + strlen(final) - 5, ".bpa");
            if (rename(s->path, final))
                err = -errno;
        }
    }
    s->start_ns = s->written = 0;
    s->xrun = s->failed = 0;
    return err;
}

static snd_pcm_sframes_t position(snd_pcm_ioplug_t *io)
{
    struct sink *s = io->private_data;
    uint64_t due = elapsed(s);
    if (due > s->written && io->state == SND_PCM_STATE_RUNNING)
        s->xrun = 1;
    if (s->xrun)
        return -EPIPE;
    return (snd_pcm_sframes_t)(due < s->written ? due : s->written);
}

static int open_capture(struct sink *s)
{
    int n = snprintf(s->path, sizeof(s->path), "%s/%020llu-XXXXXX.part", s->directory,
                     (unsigned long long)now_ns());
    if (n < 0 || (size_t)n >= sizeof(s->path))
        return -ENAMETOOLONG;
    s->fd = mkostemps(s->path, 5, O_CLOEXEC);
    if (s->fd < 0)
        return -errno;
    if (lseek(s->fd, HEADER, SEEK_SET) < 0)
        return -errno;
    return 0;
}

static snd_pcm_sframes_t transfer(snd_pcm_ioplug_t *io, const snd_pcm_channel_area_t *areas,
                                  snd_pcm_uframes_t offset, snd_pcm_uframes_t frames)
{
    struct sink *s = io->private_data;
    if (!frames)
        return 0;
    if (position(io) < 0)
        return -EPIPE;
    if (areas[0].step != stride(io) * 8 || areas[0].first % 8)
        return -EINVAL;
    if (s->fd < 0 && (s->failed = open_capture(s)) < 0)
        return s->failed;
    const uint8_t *p =
        (const uint8_t *)areas[0].addr + areas[0].first / 8 + offset * stride(io);
    size_t left = frames * stride(io);
    while (left) {
        ssize_t n = write(s->fd, p, left);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return s->failed = n < 0 ? -errno : -EIO;
        p += n;
        left -= n;
    }
    s->written += frames;
    return frames;
}

static int ready(snd_pcm_ioplug_t *io, struct pollfd *fds, unsigned count,
                 unsigned short *events)
{
    (void)fds;
    (void)count;
    struct sink *s = io->private_data;
    uint64_t ticks;
    if (read(s->timer, &ticks, sizeof(ticks)) < 0 && errno != EAGAIN && errno != EINTR)
        return -errno;
    snd_pcm_sframes_t pos = position(io);
    if (pos < 0)
        *events = POLLERR | POLLOUT;
    else
        *events = s->written - pos <= io->buffer_size - io->period_size ? POLLOUT : 0;
    return 0;
}

static int destroy(snd_pcm_ioplug_t *io)
{
    struct sink *s = io->private_data;
    if (bpassess_register)
        bpassess_register(io->pcm, 0);
    int err = finish(io);
    close(s->timer);
    free(s);
    return err;
}

static const snd_pcm_ioplug_callback_t callbacks = {
    .start = begin,
    .stop = finish,
    .prepare = finish,
    .close = destroy,
    .pointer = position,
    .transfer = transfer,
    .poll_revents = ready,
};

static int constrain(snd_pcm_ioplug_t *io, unsigned rate, snd_pcm_format_t format)
{
    const unsigned access[] = {SND_PCM_ACCESS_RW_INTERLEAVED, SND_PCM_ACCESS_MMAP_INTERLEAVED};
    const unsigned formats[] = {
        SND_PCM_FORMAT_S16_LE,     SND_PCM_FORMAT_S24_LE,     SND_PCM_FORMAT_S24_3LE,
        SND_PCM_FORMAT_S32_LE,     SND_PCM_FORMAT_FLOAT_LE,   SND_PCM_FORMAT_FLOAT64_LE,
        SND_PCM_FORMAT_DSD_U8,     SND_PCM_FORMAT_DSD_U16_LE, SND_PCM_FORMAT_DSD_U16_BE,
        SND_PCM_FORMAT_DSD_U32_LE, SND_PCM_FORMAT_DSD_U32_BE,
    };
    unsigned chosen = format;
    int err = snd_pcm_ioplug_set_param_list(io, SND_PCM_IOPLUG_HW_ACCESS, 2, access);
    if (err >= 0)
        err = snd_pcm_ioplug_set_param_list(io, SND_PCM_IOPLUG_HW_FORMAT,
                                            format < 0 ? sizeof(formats) / sizeof(*formats) : 1,
                                            format < 0 ? formats : &chosen);
    const unsigned limits[][3] = {
        {SND_PCM_IOPLUG_HW_CHANNELS, 2, 2},
        {SND_PCM_IOPLUG_HW_RATE, rate ? rate : 8000, rate ? rate : 3072000},
        {SND_PCM_IOPLUG_HW_PERIOD_BYTES, 64, 1 << 22},
        {SND_PCM_IOPLUG_HW_PERIODS, 2, 128},
        {SND_PCM_IOPLUG_HW_BUFFER_BYTES, 128, 1 << 24},
    };
    for (size_t i = 0; err >= 0 && i < sizeof(limits) / sizeof(*limits); ++i)
        err = snd_pcm_ioplug_set_param_minmax(io, limits[i][0], limits[i][1], limits[i][2]);
    return err;
}

SND_PCM_PLUGIN_DEFINE_FUNC(bpassess)
{
    (void)root;
    if (stream != SND_PCM_STREAM_PLAYBACK)
        return -EINVAL;
    const char *dir = NULL;
    long rate = 0;
    snd_pcm_format_t format = SND_PCM_FORMAT_UNKNOWN;
    snd_config_iterator_t i, next;
    snd_config_for_each(i, next, conf)
    {
        snd_config_t *entry = snd_config_iterator_entry(i);
        const char *id, *value;
        if (snd_config_get_id(entry, &id) < 0)
            return -EINVAL;
        if (!strcmp(id, "type") || !strcmp(id, "hint") || !strcmp(id, "comment"))
            continue;
        if (!strcmp(id, "directory") && !snd_config_get_string(entry, &dir))
            continue;
        if (!strcmp(id, "rate") && !snd_config_get_integer(entry, &rate) && rate >= 8000 &&
            rate <= 3072000)
            continue;
        if (!strcmp(id, "format") && !snd_config_get_string(entry, &value) &&
            (format = snd_pcm_format_value(value)) != SND_PCM_FORMAT_UNKNOWN)
            continue;
        return -EINVAL;
    }
    if (!dir || strlen(dir) >= PATH_MAX)
        return -EINVAL;
    struct sink *s = calloc(1, sizeof(*s));
    if (!s)
        return -ENOMEM;
    strcpy(s->directory, dir);
    s->fd = -1;
    s->timer = timerfd_create(CLOCK_MONOTONIC, TFD_CLOEXEC | TFD_NONBLOCK);
    const struct itimerspec tick = {{0, 1000000}, {0, 1000000}};
    if (s->timer < 0 || timerfd_settime(s->timer, 0, &tick, NULL)) {
        int err = -errno;
        if (s->timer >= 0)
            close(s->timer);
        free(s);
        return err;
    }
    s->io = (snd_pcm_ioplug_t){
        .version = SND_PCM_IOPLUG_VERSION,
        .name = "bp-assess",
        .callback = &callbacks,
        .private_data = s,
        .flags = SND_PCM_IOPLUG_FLAG_BOUNDARY_WA | SND_PCM_IOPLUG_FLAG_MONOTONIC,
        .poll_fd = s->timer,
        .poll_events = POLLIN,
    };
    int err = snd_pcm_ioplug_create(&s->io, name, stream, mode);
    if (err < 0) {
        close(s->timer);
        free(s);
        return err;
    }
    err = constrain(&s->io, rate, format);
    if (err < 0) {
        snd_pcm_ioplug_delete(&s->io);
        return err;
    }
    *pcmp = s->io.pcm;
    if (bpassess_register)
        bpassess_register(*pcmp, 1);
    return 0;
}
SND_PCM_PLUGIN_SYMBOL(bpassess)
