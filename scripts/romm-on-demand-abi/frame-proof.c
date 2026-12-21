#include "libretro.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static unsigned total, valid, nonblank;
static int fmt;
static bool env(unsigned c,void *p){
 if(c==RETRO_ENVIRONMENT_SET_PIXEL_FORMAT){fmt=*(int*)p;return true;}
 if(c==RETRO_ENVIRONMENT_GET_SYSTEM_DIRECTORY||c==RETRO_ENVIRONMENT_GET_SAVE_DIRECTORY){*(const char**)p="empty";return true;}
 if(c==RETRO_ENVIRONMENT_GET_VARIABLE){struct retro_variable*v=p;if(!strcmp(v->key,"mgba_use_bios")){v->value="OFF";return true;}}
 return false;
}
static void video(const void*d,unsigned w,unsigned h,size_t pitch){
 total++; if(!d||w!=160||h!=144)return; valid++;
 unsigned b=fmt==RETRO_PIXEL_FORMAT_XRGB8888?4:2;
 for(unsigned y=0;y<h;y++)for(unsigned x=0;x<w;x++)if(memcmp(d,(const char*)d+y*pitch+x*b,b)){
  FILE*f=fopen("frame.raw","wb");if(!f)exit(4);
  for(unsigned yy=0;yy<h;yy++)fwrite((const char*)d+yy*pitch,b,w,f);
  fclose(f); nonblank++;return;
 }
}
static void audio(int16_t a,int16_t b){}
static size_t batch(const int16_t*d,size_t n){return n;}
static void poll(void){}
static int16_t input(unsigned port,unsigned device,unsigned index,unsigned id){return 0;}
int main(int argc,char**argv){
 if(argc!=2)return 2; unsigned char rom[32768];FILE*f=fopen(argv[1],"rb");if(!f)return 2;
 if(fread(rom,1,sizeof rom,f)!=sizeof rom||fgetc(f)!=EOF)return 2;fclose(f);
 struct retro_game_info game={argv[1],rom,sizeof rom,0};
 retro_set_environment(env);retro_set_video_refresh(video);retro_set_audio_sample(audio);retro_set_audio_sample_batch(batch);retro_set_input_poll(poll);retro_set_input_state(input);
 retro_init();if(!retro_load_game(&game))return 3;
 for(int i=0;i<240;i++)retro_run();retro_unload_game();retro_deinit();
 printf("callbacks=%u 160x144=%u nonuniform=%u pixel_format=%d\n",total,valid,nonblank,fmt);
 return total!=240||valid!=240||nonblank<2;
}
