// Optional LD_PRELOAD for renderers that reserve DSD for hardware handles.
// Only a handle registered by the test plugin can be reported as hardware.
#define _GNU_SOURCE
#include <alsa/asoundlib.h>
#include <dlfcn.h>
#include <pthread.h>

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static snd_pcm_t *devices[32];

void bpassess_register(snd_pcm_t *pcm, int add)
{
    pthread_mutex_lock(&lock);
    for (unsigned i = 0; i < sizeof(devices) / sizeof(*devices); ++i) {
        if (devices[i] == (add ? NULL : pcm)) {
            devices[i] = add ? pcm : NULL;
            break;
        }
    }
    pthread_mutex_unlock(&lock);
}

snd_pcm_type_t snd_pcm_type(snd_pcm_t *pcm)
{
    pthread_mutex_lock(&lock);
    for (unsigned i = 0; pcm && i < sizeof(devices) / sizeof(*devices); ++i) {
        if (devices[i] == pcm) {
            pthread_mutex_unlock(&lock);
            return SND_PCM_TYPE_HW;
        }
    }
    pthread_mutex_unlock(&lock);
    snd_pcm_type_t (*original)(snd_pcm_t *) = dlsym(RTLD_NEXT, "snd_pcm_type");
    return original ? original(pcm) : SND_PCM_TYPE_IOPLUG;
}
