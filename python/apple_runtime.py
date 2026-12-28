"""Local Wrapper lifecycle and guarded runtime imports for the desktop wizard (#101).

The application never installs Docker or executes commands supplied by a renderer.
A pre-existing Wrapper stays caller-owned; only VM/services started here are stopped.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import io
import json
import os
import platform
import re
import shutil
import tarfile
import threading
from functools import partial

from runtime_catalog import DEBIAN, select_component
from windows_system import WindowsSetupError, import_component, verified_download
import zipfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import click
import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field


# Public profile hashes pinned to Wrapper c87379dc611e48d92d7dbd55d70ec337b0b12dab.
# No Apple code, APK content, account identifiers or session files live here.
APPLE_PROFILES = {'arm64-v8a': {'architecture': 'arm64-v8a',
               'base_manifest_sha256': '9aef5c901453199ddfbca184eabd5237b0a287dc1af4fbdad56368bfd3c9c5f3',
               'split_manifest_sha256': 'd13b9dc7e896ce4c1427f56b2f8216f5c9e2223ea1fcf66d09c046348bb57f2e',
               'apple_libraries': {'libBlocksRuntime.so': 'f7ebfdcf5115c6bf2073c79c498bcf6652f2501a697774a053cab4f6cf3e638a',
                                   'libCoreADI.so': 'db8779a9e1b026a087cd9a35c7d69f8af51418a29249ef325e6391ec560f6f47',
                                   'libCoreFoundation.so': '9ccf6cd1507a3682084ebd3f749932f588430c092ba8fa9fbfbd44fea4abc7d2',
                                   'libCoreFP.so': '27200468fbe5e4404edf466e3dd9d5f2fa01fe5835dc60aa76619d55721a447e',
                                   'libCoreLSKD.so': '36e49510c1c3b0c133b263cfc6996f79cda112320b51d5f9dbaa1175cab6d8d9',
                                   'libandroidappmusic.so': '3e0af0b8aa95bfc79a27d7dba54fc3ee77f6878347e63f4ea549713b0fdeb26e',
                                   'libc++_shared.so': 'a94a44bc0abd5729ef55a43b3afcacbc064b7c40041c9df4c33950a60f36652b',
                                   'libcurl.so': '42226f2c2e9151d59e9db9020fb115dcbfe4396762946437c62b12a3c3000fa7',
                                   'libdaapkit.so': 'e38a16d14979f3c6ab884fbb6510c526667d5b2e90e86fc96e9d7dbcc862fcae',
                                   'libdispatch.so': 'd82bcc112e828fe23111e9de5359a5f242aa3791c891fefb3c13a08600c2dc86',
                                   'libicudata_sv_apple.so': '62f30712e07a85fcb2977a613cbb2fd95f6224029ca2438a749cc7390fb89e4e',
                                   'libicui18n_sv_apple.so': 'd249ef1f5e5994a6800966daa2ec9a00316cadb4ad8e9954afeb66ae8aece0a4',
                                   'libicutest_sv_apple.so': '84c72c42616a4e7b403c83ec339a3035cbd8d4054ed7a117fa93af264a34a8d0',
                                   'libicuuc_sv_apple.so': '391fac15907aa57008ad4f61b5053b6f55f5d17946adb3bc949f7d58dc2fb885',
                                   'libmedialibrarycore.so': '8b04fc00c9936e8be774659896bff2d9e4434eb1b252df458c66e26dc8b88be3',
                                   'libmediaplatform.so': '6f5e1121441b21ec42b854576858fb27617e74441d420c46d824666ec152dc34',
                                   'libstoreservicescore.so': 'a6b3440c5e2bc747cbc50cf0d337c7ff42dcd5ed5ddb8080889fa63c1263df16',
                                   'libxml2.so': 'a7349a425f3cd59080d661b0507cee1c0057c7ce5db791c73078dac26bbc6dd5'},
               'apk_split': 'split_config.arm64_v8a.apk',
               'elf_machine': 183,
               'profile': 'apple-music-1109-arm64-v8a',
               'android_system': {'bin/linker64': '89f530cb4aee482c8e3dc34a43a94acfa18f0632a4a315583af92e21117b5006',
                                  'lib64/libEGL.so': '0cd67d47a531e1be95f1ebe1d55043e374d3f8ce498c752dae656a0bea8b8ae4',
                                  'lib64/libETC1.so': '9477838b36672691ad3071ac6dbac20dbca43d608663db9ac9b9ca830eecb5fd',
                                  'lib64/libGLES_trace.so': '7beec44ae8bef4e61e2c47d2f04e22dc48821b6102e0bfa8b8dcb61621af50b9',
                                  'lib64/libGLESv1_CM.so': 'a64e796eb683007c157c74cf250d2604a35b7ec20784e7df352e7756b65f2ed9',
                                  'lib64/libGLESv2.so': '73d89aa60cb3e916ed6855942efa5fe943141814dbad857854ad575b244d812d',
                                  'lib64/libLLVM.so': 'a655d05bd577b3380033fa84e66e5677478c5f24f9a213c89661f0ed1009fd8a',
                                  'lib64/libOpenSLES.so': 'e6f9e61eb33dc78b04f43150124573d6ecdd911c4381585a468066de80c2ad0c',
                                  'lib64/libRS.so': 'f5bbd1864c1d33f4a75010944c98f880916734513a662acba499edf396dc85ec',
                                  'lib64/libRScpp.so': '4a293203213421e0f9674849c4b32165795ca9a496bc2c1548722a76ef5e212c',
                                  'lib64/libandroid.so': '2e24d2fcd2800ee0e041bd0acb590c70b5c4c86aeb41a60db39481dbac8a878d',
                                  'lib64/libandroid_runtime.so': 'c2749580dd52b1bf5b67d33f68a828b4c41e74bab9e211900ab38f0f57913fa5',
                                  'lib64/libandroidfw.so': '5ae6a507ddc0126cb8b3a0d75e3b3d2ef56ba69166f1cd89821b4c0d04fbf208',
                                  'lib64/libaudioutils.so': '28d73d0859d6a9db34f0359ab83fb6bee352d1c5fabb46910a9d4c07a26ad887',
                                  'lib64/libbacktrace.so': '137e0029678383e7efe715ee6e75dc4833f88c224e8ceef4b1297fdeb50edefe',
                                  'lib64/libbcc.so': 'babd72ed6d5f8c7e221fc0f30e13529357683ad8fbaed781d77dd7c9955e326e',
                                  'lib64/libbcinfo.so': 'ea0b40b279107af86a159536deb8819544f33dd478829d6cc582d01640424e8d',
                                  'lib64/libbinder.so': '5847ee51c3bc96af1ed08b8a2b23a91853185e4e91121adccbbed2c38c2540d2',
                                  'lib64/libc++.so': 'e255ce426593c963283c3702b444c90b60c5c99b82ac95b78335a72bd6aaea9d',
                                  'lib64/libc.so': '659d21c18e2e3ea83621555227d7b931bf9db7c1a413caf10ee1fd4408ec7dee',
                                  'lib64/libcamera_client.so': '4c088e43c35fb210f21fd4f899c69db11d2ac1e4d409567c09ea65e789215593',
                                  'lib64/libcamera_metadata.so': 'e49d55a4c767a0fcdf596d66e694007352e6369e41e7bee0e30df724f448ba1b',
                                  'lib64/libcommon_time_client.so': '654e69d7b891b6c6a2b5e370b0b5e47e09ed67a705626e2196b8c6ef3195a28c',
                                  'lib64/libcrypto.so': 'e1bc23079146cdc600cbfeb82a4a084f3a6908c76b48f41fd21211f63c8da8af',
                                  'lib64/libcutils.so': 'b5a40fa431f1841cda763ec4b10cb89af9df823fbd65836e0c79aee0cad7186e',
                                  'lib64/libdrmframework.so': '326b6d3197f76745ecb9e51817b7a4d031c9c84e28a37337f645286a8fe1df29',
                                  'lib64/libeffects.so': 'e821b2dfb55abffc0d67948105ce042a70dbde905eb85d1597b5ba82f330a472',
                                  'lib64/libexpat.so': '0cad10b0f6770d5bd68075e486306ab5389c773b623d5d163abba54ebd0a3ec2',
                                  'lib64/libft2.so': '4420226d33f197f91e8e9eb5c1487f3060f334176759924d7660b5837d67eba0',
                                  'lib64/libgabi++.so': 'dc11e7d6c0111598366dfdbd76251ce424336a8eec88299a31bf0988fb503145',
                                  'lib64/libgccdemangle.so': '7b96280ca7f72fea67abb83d7b45670899f5c2d165bff22082763843a6f8c907',
                                  'lib64/libgui.so': '23e282ee6aa752bd93f12d52fccd70a30660e98f35bdf14aee3b45cf4a1f2346',
                                  'lib64/libhardware.so': 'e0adae13e59c1ef61e91841284e9a4d1edd0b8b377dafc9cb1c62e9ad2d84fdd',
                                  'lib64/libhardware_legacy.so': '8c99a78242f3e70e58717f39da6a775f21dedab124012786bbb7ab8ec0171b1f',
                                  'lib64/libharfbuzz_ng.so': '2ee7516e4b7000377137714db2734179a0e71f4afc74710df685cd4758416786',
                                  'lib64/libhwui.so': '1c0cbcc2292b30b4b49c641596cf91feae53f87e3560fc3c23a52b58b702fda0',
                                  'lib64/libicui18n.so': 'b543a4a0ef8356b1095f91b3352556d0d91562b89b556d0bfce3e44cf3b2a0d9',
                                  'lib64/libicuuc.so': '4f20375fdeef3bfcde402ea7f2f93a88014222842d41679d61d411b0a455f281',
                                  'lib64/libimg_utils.so': '79769265c9bda7286dac7c34116a748e43bf8c0680f14712a24a33bcffd28073',
                                  'lib64/libinput.so': '01518687ee722baa1c79d392037409907a8f9aa1babb54aec4b36ae29ace4fde',
                                  'lib64/libinputflinger.so': '76f3b0fdab740ae407cc037a3dac3e259a8b127364fbc33af7a78906f1bf46d0',
                                  'lib64/libjpeg.so': '3470636fd1c7c303c59157f0cdc302308815e9b332e9ee335df7861e494b930c',
                                  'lib64/liblog.so': '2537da397e5417b925267cb62c313ce1f4b8ab62fd6989b0e8bdac7892051bc8',
                                  'lib64/libm.so': 'e9dbef4b2902ca8da0c36c0b52a7fc8b4ab045308cbd1d03174286a8d142eccf',
                                  'lib64/libmedia.so': '2cdc4b27f625bb623f12fdd84ac9db276d2f6db7fb95026aabc79512370e22a7',
                                  'lib64/libmemtrack.so': '0c1241961d924c6ccd5af43497c8f684d8dcdb52f82847b4c1eaa5bfe01d6798',
                                  'lib64/libminikin.so': 'a949d61f0f89c47c77a60e51b91d0355e907fa452d1056be108349c15517fa04',
                                  'lib64/libnativebridge.so': '359a8f005840445971de26490410b0c41f08aabce4b7eac39f341fd6ca289996',
                                  'lib64/libnativehelper.so': 'a0f70bab4ddca7e9f1d350245f9912282b87eeea91df283066c348412ed84650',
                                  'lib64/libnbaio.so': '9753833073cea1e225ac2cb2f547241d250900efa08434468052cb76ddbe9fa5',
                                  'lib64/libnetd_client.so': 'e68eadae0dd59e9cdc9cf8077ae458816788afacea68919ce6e51e830a98cd29',
                                  'lib64/libnetutils.so': '5ef491e362dde12c779e9342e863263249b226c7b385733f5f9faf19f8cf374a',
                                  'lib64/libopus.so': 'd05d2ee653d00ffe53338d841b2b9fed2e979e40d5b3bbc2b438d0603ab3c096',
                                  'lib64/libpcre.so': '46229f7fd0dff4814aaecc8df2030d36ce1ac517880433b25054fb2285fd26bf',
                                  'lib64/libpdfium.so': '4cbb3799ebf90884fd8083f662c96d6f21483c9a3c8bb8ab49005012fbe99b64',
                                  'lib64/libpng.so': '309934f1ec93c028db323e4567d9fb80fdb9fa3fd56fe0fd0109ffabd289d6c7',
                                  'lib64/libpowermanager.so': '1c03f0a4f693a762c4e18421d2a1f8940daeec47cdcd2d86a10eb6bae6301cd7',
                                  'lib64/libprocessgroup.so': '7e30271e2edb356862bc119a968eee0f211db0ff28af491d9c31702b55beae7e',
                                  'lib64/libselinux.so': 'b0037d63c28b455e605958c30e42d9378ae6824e79f29e3b182ae1004082f31d',
                                  'lib64/libskia.so': '1458e674cebd11b50c93fce4abdd258cff8fd3033e9c7c546b6088e0f842e3d0',
                                  'lib64/libsonivox.so': 'c7a0ff605a1f50ada52891042639aa8cdcb355df7391a08347d33556ae1f1639',
                                  'lib64/libsoundtrigger.so': 'b5f04e600b54516e411816e6deaca681328de861c515dc6b4808be9f0a057a8a',
                                  'lib64/libspeexresampler.so': 'dceb2fd2c9e87e7f393846f92574161312a31c237132eacbc36bca930cc839ba',
                                  'lib64/libsqlite.so': '1c770ecfd71bfa8a994de857449363152f071b7eb24a8d9f8f7686c5b0a1b40d',
                                  'lib64/libssl.so': '1879b632f756c436fabb8ca4811ca9b8af49e4068f68ad7b261c9bbe8ded3332',
                                  'lib64/libstagefright.so': '00b94b0cd40f2b89a52a6a8b53e4abf23767fcfb0f7fd4cfc4880354571e4782',
                                  'lib64/libstagefright_avc_common.so': 'ec3ec349b4c19930b3c4cec4e6723495c9cb92c4c28033e01e5019cfca4b15cb',
                                  'lib64/libstagefright_enc_common.so': '7424950dc6959db9ea73c082245174245dada99d6d80d1d47e6feeed3c8874cd',
                                  'lib64/libstagefright_foundation.so': '129d3d7bdc1341290e929cd6f2952a62f86c9785a1e2b2310d52073eb74a3813',
                                  'lib64/libstagefright_http_support.so': 'f0ed814d40b2fc46de167cd081ce195338bb669011c49d79ff6bd2e4fd7113bd',
                                  'lib64/libstagefright_omx.so': '6e5f4704f05c7f2b6e6ce70ebb7a66e42466b2597b400de081416b53a0ae0662',
                                  'lib64/libstagefright_yuv.so': '2d03e5c45eaf206cf8229963ee1a69375fd87957d6378fe10138fc4035867a47',
                                  'lib64/libstdc++.so': 'a1a7bbaa275dea74aa7aef20ee53f77c2b607bd035cb6bf28d2daaf6b60e7e1e',
                                  'lib64/libstlport.so': 'cd3b5629c574c3340d5d277f22d3903aba0db5ca0704b044c0587b2f16d47825',
                                  'lib64/libsync.so': '5cc064479293de7a7e78cce715900b157ee98f0c3748377c0f5dac31f7fb3fe6',
                                  'lib64/libui.so': 'd9bb04eee8399d89f38208e7f0d733c358b630c0c571a4addb39c953601784d4',
                                  'lib64/libunwind-ptrace.so': 'd305606d1096a8c7325f7a6c87279306ed33f8cb33e696d183ce21badd56c71c',
                                  'lib64/libunwind.so': 'c5fab447a096b570c267e714b864ae29d3bcd4eb0bb0f16a22404b159fef0b3c',
                                  'lib64/libusbhost.so': '5be0c5b127c2f9feccbeed65fd1a9fe91542bebae677a611d882243b875841ad',
                                  'lib64/libutils.so': '42f589f49912f34b25c7d579bf8a66764a1267b9e078619aa7d26faab014e66b',
                                  'lib64/libvorbisidec.so': 'bfba62d8598022b778805482e5c1b4c6297e80bf7a58634ccfa3e3561927c3bb',
                                  'lib64/libwilhelm.so': '8418709da5ec21fae5dbfd73da7dce813d5b2635b7438a7346251392f27e769c',
                                  'lib64/libz.so': '26f0f06e40b212bb55f17eb4df812438b3e993e6485f6267bdd4225d2dfda8e1',
                                  'usr/share/zoneinfo/tzdata': 'd67e16abbc9c83ec0439e99e056e2d06616f0190fe218a44b74bbb2be865627a'}},
 'x86_64': {'architecture': 'x86_64',
            'base_manifest_sha256': '9aef5c901453199ddfbca184eabd5237b0a287dc1af4fbdad56368bfd3c9c5f3',
            'split_manifest_sha256': 'ffec778d2e997ea8ff9852f1d2ba08b8c82ee6cb12e3ef2621ecf1f31da17a2f',
            'apple_libraries': {'libBlocksRuntime.so': '9814b756ae173a546eb12bf1019746f14b17a6546806445ff67f75b0aba8856a',
                                'libCoreADI.so': 'b5b971cea0bbe828bdcfaf219fd91fc1e37cf8daee84001ef917d0b1c2b985ed',
                                'libCoreFoundation.so': 'c5727cecfa18833a6828caf2072aa6a4edf39b73752597e4de35854ea9a71ce0',
                                'libCoreFP.so': '81ba0dbd857a9e76402434ee13756051a77de91ec18d637ea4350687e0da39b3',
                                'libCoreLSKD.so': 'bf813206d382bd8b27384bd546a5b9aa730df32c8543d709756b081b619a8b3a',
                                'libandroidappmusic.so': '2fcdf31a0b3f0f8841ef63cf46efffcf9672a2cea0eef5b066c537d43e293083',
                                'libc++_shared.so': '82ffc20ba230bbdd031b27853d6cfaaa27079aabe6dd478cafd9b6fa866a35c2',
                                'libcurl.so': '922d6c70ab8a86a761046c70902d3d6c56b136fb2a3b21dbc5a4e3fe5f6130ae',
                                'libdaapkit.so': 'e70575f2f3279141d03c91dff7400151e321fb30051f170e25bdbeae862a7bbd',
                                'libdispatch.so': '7d360c1e81c6982b70b32bdc4e343fd586d727722fd6562df211aaf1955b0e2c',
                                'libicudata_sv_apple.so': 'afe9021fd9fee67f1f2909f3bb603f0362e93be5ef761d4dee9812249b2aa0f0',
                                'libicui18n_sv_apple.so': '7ae2e3c0e78e54e94a2ce2d7f3efbb4375e2505769f4ebeb43f05ac7d344ff76',
                                'libicutest_sv_apple.so': '3bc7b14ca5a9eefcbfdbaa943a0ff81a9406832ecd6ac5d18fb818569a733750',
                                'libicuuc_sv_apple.so': 'cac055936358d0ea35021240a7a36a2110994f3c8883a47bb28fd2c634e6f069',
                                'libmedialibrarycore.so': '3c42bf5f52d90931d65e463f44720a28c60f575416a6420ad71682e1be91e6b7',
                                'libmediaplatform.so': 'cb4ab591e0ea6c74cbcbe23b616566425172efc77f83933b6aa7a3ffcc88de6d',
                                'libstoreservicescore.so': '0ba169fec7b5a0f70113ab01ba6c60b893c36f9aa080797b13d3830dd3784010',
                                'libxml2.so': '41422a7384114f4a98fa7a09e019c9f2aec07c429d6d2ae4b63022b111325109'},
            'apk_split': 'split_config.x86_64.apk',
            'elf_machine': 62,
            'profile': 'apple-music-1109-x86_64',
            'android_system': {'bin/linker64': '85982b4aa9a0a5f24f8c1dca285ba08eb6a5dcdbb9820ac719a7e3c77aa4c737',
                               'lib64/libEGL.so': '3897b833e0bf0d56c5ec3895a28682d8273d7c4df1ced68ff06e62979827a94a',
                               'lib64/libETC1.so': 'a48f6370d303952bca9c3fd2c0b4c97a31a0a5930c9bfb0d974cff513ab6638e',
                               'lib64/libGLES_trace.so': '9875cf00f54c17c26f7a1270f33e1ec7edddd0890cb700e37c9537692d99fd56',
                               'lib64/libGLESv1_CM.so': '12cce12f3177ddadaf30b904f9cf426d3e9c71aad55d4c25c04e6f3fef90b0c0',
                               'lib64/libGLESv2.so': 'ee1d8a85e80f4805137888793f13906cc20dd2ee06dfba909fae0ecbf69ef49e',
                               'lib64/libLLVM.so': '3cb17292f33af0b6ad2de8c44e6a9fcd25861f933d03a554b9671803bdd1232e',
                               'lib64/libOpenSLES.so': '9bd7f62f3b5f047c6f60c7a97fb4be64b1caadc8ea7ce468c3a8e20be5cbb89f',
                               'lib64/libRS.so': '959312aa5bc0ea5a898999c75b924805d5ea3960999633d2f5be1528e0d31c2a',
                               'lib64/libRScpp.so': '83d0b08309a64ec9bf60652ef96b7f2579635039736e463247528352712de97c',
                               'lib64/libandroid.so': '8e9ee27bc19bd3a3b9e1bc24301bf385a22ff18c9f97fff19679ce885f18742e',
                               'lib64/libandroid_runtime.so': '6b7f3fe6db03e2f6e0118504f1c40a89fe28000ecd04d6d2a20961f102306d8d',
                               'lib64/libandroidfw.so': '546535df9106b347525b749b68cbb1372939795215f32005b160563205d31ba2',
                               'lib64/libaudioutils.so': 'ad6657529259260ce78fb57a85f52f8f237e02f78c8d75d16588c8bfe807e39a',
                               'lib64/libbacktrace.so': '97046a07be82e646f2da90dae7ed0cf9b69b076c3100f678622db93d72e4517b',
                               'lib64/libbcc.so': 'f6a519e0452b736733ae673cfa91dec3d526f27d03807531444177f6b0d6237c',
                               'lib64/libbcinfo.so': '0f69323449c8053695b63c818aa0bdcb32dab1f1aa54f3df760211076e524c04',
                               'lib64/libbinder.so': 'b6c0890b23ab130961196e5c09d0e4afc5901a61f1f06f202aae6b63e55fac30',
                               'lib64/libc++.so': 'c854f749424bc2019d36bef9da63a185569c6a70613b3db8830d62b99e4c4e87',
                               'lib64/libc.so': '421be2eaae5cd2c730048b4b8ea176d4287e21b126ead4075a52a9b9cc41e51e',
                               'lib64/libcamera_client.so': '4b010eed0129633663298cc569790cdc930b389950ff6b4b567f67927237683a',
                               'lib64/libcamera_metadata.so': '1681a88f4d5e3a0a997f03c052b5a1ea9738181b8149d5a6f16ba20031895ebf',
                               'lib64/libcommon_time_client.so': '54e47ca25a77dd067bc1b331a30281a4217dd7e812f46bb889be168bf157e549',
                               'lib64/libcrypto.so': '8cff426b8b966d465dda91984a87a1272cb23b8b405c1592d6e6e9a57879f7c5',
                               'lib64/libcutils.so': 'e50b38ead1b65a9910ee8274a207af1abda6db7880cd7722d2a8eb3507fd4b27',
                               'lib64/libdrmframework.so': '0914786cbacc464409a3a25eae291568f98917d42b64f3f14a181769f7db6749',
                               'lib64/libeffects.so': '3ee4c19e86a8a98426db97f210cccd98041a0a77bc1308f3faba3ffc2d6d2291',
                               'lib64/libexpat.so': '7db72b51eee87b8162df047b5a4eaf086bd076bd8e37b88f5c84c567f75f721b',
                               'lib64/libft2.so': '8ac64e7b7fe86be6fbb717f1981c96cf5974f092e364397c186f98017ce84195',
                               'lib64/libgabi++.so': '332cdd74588f040422b21b37ad16264cabdb50c64f8c7a18b6184498a89b4c66',
                               'lib64/libgccdemangle.so': '6724c3212b762c8c5dbcb0f76d485204f49542923540d97b4a27ee8a6b18a851',
                               'lib64/libgui.so': '462d0013640d9074639ddb222c4ca6a4e798a9f9af0ed10dc734501fc8c90a28',
                               'lib64/libhardware.so': 'fdfe37ace293f0a766f13a632ff4b21223abb0897ea807c875e45846b12a7b30',
                               'lib64/libhardware_legacy.so': '8842fa4376ce6388f7538a1a347f94cfa25f06ddc2c012265831a077d5a67336',
                               'lib64/libharfbuzz_ng.so': '5435e3617594fd1e738d2b920cfdc4a1d22ef85363186a8ec8e2f70c3cb27679',
                               'lib64/libhwui.so': '6b057a0892f6c333f15848ab124ba346d745bb8ba82314acc6a90ba3243270e2',
                               'lib64/libicui18n.so': 'ae6c3d0989db44b5b6c75f858c9d7e3021248a714b5569507f4f7b94ab4b1440',
                               'lib64/libicuuc.so': 'a59d30bfd8104bf23ffdae1f07b9f7e7316f65b5b3a3d5b81c45694d84b84a0c',
                               'lib64/libimg_utils.so': '94ea3388b058103be175086fe664f8db6a3630d1e825b70fd720ef549e59f9f6',
                               'lib64/libinput.so': '0c5a1f046291d390806927d9c9dcc44bddaa51e4ffb41671c83d44172855dbd4',
                               'lib64/libinputflinger.so': 'eccfdf5e7d4f7d853dec1fcec6f20e9088c3eb362163682aadf4d0e39f3c14da',
                               'lib64/libjpeg.so': 'e7a24eff0714521e37527dece9214cb1f19d46e2439411f2f8d49eb575d1c5fb',
                               'lib64/liblog.so': 'f312d563748c1e15cdc3ec3469b16331f7fdaa6ad9b922c7ccbbf1ad38840d02',
                               'lib64/libm.so': '0aa4a18dcc9ae8091de4e6636e143ff62e04c800bffafe2f1315427a33a62e84',
                               'lib64/libmedia.so': 'ec9ddd6841221d362214fcec50450e7c0a8ae1d3f4af3788b3da381e2acb817c',
                               'lib64/libmemtrack.so': '59ed8b60461b327ae1497178800788daa7253d1e736bae6005d22bdd31b31fc4',
                               'lib64/libminikin.so': '6b89b31f2d803fb944610e33b3a3b018fb2c04ea3f25bd7a35fa9a4355308579',
                               'lib64/libnativebridge.so': '2ef850ef9e41e7faa4677a528022b8350e2878b970412a1ad870c5a814856aa4',
                               'lib64/libnativehelper.so': '1f7a91bb32248c0cba1af91a315543d25cb8d7d48365aeaa53884452e07103bf',
                               'lib64/libnbaio.so': '020203924ddc35e0b1ca11b5a4d7e97b2ebe072ea094dfcb1704350ef94e7a69',
                               'lib64/libnetd_client.so': 'c3c8242fcfc83abcafaafb5f25016884ff98ba131711bb5b04c558b831a26d40',
                               'lib64/libnetutils.so': '1f59f6798eb13528b71435d5ba0825847acff5edb3cebdfbb09337874a119c57',
                               'lib64/libopus.so': '76b2e2dd4270200f846feac778397eecfa94e1dbf0b0c46a18fcd43b4e80b1cf',
                               'lib64/libpdfium.so': 'e2e03e9d4c617659705bac564664feb7fd881a725e6b767dfed4d101d9f2f1f1',
                               'lib64/libpng.so': 'f1c5bfc2d5d4270581e5e5b6e9a911742658136efb5f977af5d5930557a8bf62',
                               'lib64/libpowermanager.so': '036fb1c24391a75b7017fe95c83dbd8f0623fa1e504903ccd2ca685ca8345eb0',
                               'lib64/libprocessgroup.so': '6158400be15bc9d3ef89b1d0b0e79bb280d62fd4cf63307493b55762e5a9df00',
                               'lib64/libselinux.so': '2f0569cb34e7b11302142b7cb8a34efefc8bb8472b6b1a6c7d39b7c23f20af09',
                               'lib64/libskia.so': '5db2ed76d49a752b0d3538f1aa865a5eb71a0fd0e02ac4aaa54bc4d80cb956c5',
                               'lib64/libsonivox.so': 'f17ded03cdd3569cda816082e7b156861414b21dbe87f92545b8b3b22724fcf8',
                               'lib64/libsoundtrigger.so': '225358c3a5f3c9b84e239c11505bf3317960aacf931f5baf2186645c175d1756',
                               'lib64/libspeexresampler.so': 'cccfaab64e58ce9e8d57539569c052c3acd49f58fced0c0ce3fc88a2b99b2106',
                               'lib64/libsqlite.so': 'd0b7e563c0b874a11ef0d1c48bd86d0dbd3216510dd27ab8f6db317eb4199963',
                               'lib64/libssl.so': '8051495241833b0c86ceeca51bf0d360ff58c220d75d630ecf7dedde13026a63',
                               'lib64/libstagefright.so': '0c7de7fffa5cb1d0d6998b5fc11ccf90e49e17b6949e0b7b8dd4ae42bfe97332',
                               'lib64/libstagefright_avc_common.so': 'f5354c23f43746c5a8d2050d1c2163a0755abd94c2bc059aa25fa257af3648b5',
                               'lib64/libstagefright_enc_common.so': '74c1442a588683dd313ac96a024bf4ac9a4b2ec7f05ee56e2a89db542d5aeb64',
                               'lib64/libstagefright_foundation.so': '39b828c6b05f5990f151d92ded661334ffe978887df936b5f24ca8bd0afa471f',
                               'lib64/libstagefright_http_support.so': '120e2907561a0b72ae4a502352845209516950697b0c912f251d9da1eadfe69e',
                               'lib64/libstagefright_omx.so': '0d9fed3e95ff112d7833994223e6197f7bebc17efec3befcb71e7e30ca5eb410',
                               'lib64/libstagefright_yuv.so': '91b6a7bdd92e20b1a61f3722cde6730dc4530f2d37d0bf26c6e9dfb0ede823be',
                               'lib64/libstdc++.so': '4d65dd2fe51ac841cb734ce198c6709d5dd2e76393964ac7a6ebc99306ff38d3',
                               'lib64/libstlport.so': 'a8a1b79a77aff5918477c2b52f14ebc3715efdf73c05c3a79396e03384f27bec',
                               'lib64/libsync.so': 'fdefe4820145826961a830f865c686b09eaad25a14640b92f04ef0a662d8b31b',
                               'lib64/libui.so': 'a7674dd0ccad7b55f60221961bda68862a527f3921951b65e89694a2f454abfc',
                               'lib64/libunwind-ptrace.so': '481de65399c61d0671b43abc37086ec9550044f08800412cba9b52f5dfec8d6c',
                               'lib64/libunwind.so': '93579f0545253735391b1dc27a69e44ca8b8237967ef66646afa028cfb093816',
                               'lib64/libusbhost.so': 'fc7f99a6b03889b31d70008e31a939941e2668281b91995131a7ad4f53cbf3fb',
                               'lib64/libutils.so': '0697bc44481570774af63367e7082c01297997bec0ca86f488948e25a986e2b7',
                               'lib64/libvorbisidec.so': '83eccc34fcb87cccd05422bda279d3af87e70e803d2dacb2f55fc2cfd2a5de5a',
                               'lib64/libwilhelm.so': 'ad6cbba01c6fb9cdf6d33082441ba1a04f6e4c030df6026403f59a1c93e8e6e2',
                               'lib64/libz.so': 'e953e12985e0d756445e49ace84bd7c0e25c48616d3a572b0037a4c920b38e22',
                               'usr/share/zoneinfo/tzdata': '39d912cc250447fddb069d7c19823a6db0050c8d93d85d438636be14795c6aea'}}}

MAX_IMPORT_BYTES = 12 * 1024**3
MAX_IMPORT_FILES = 20000


def loopback_url(value: str) -> str:
    """Never send Apple credentials to a remote host or a redirect target."""
    try:
        parsed = urlsplit(value)
        address = parsed.hostname
        local = address == "localhost" or bool(address and ipaddress.ip_address(address).is_loopback)
        port = parsed.port
        if (parsed.scheme != "http" or not local or not port or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise ValueError()
    except ValueError:
        raise ValueError("Wrapper must use an explicit loopback HTTP port.") from None
    return value.rstrip("/")


def _safe_member(name: str) -> str:
    parts = PurePosixPath(name).parts
    if (not name or "\\" in name or name.startswith("/") or not parts
            or any(p in (".", "..") for p in parts) or ":" in parts[0]
            or str(PurePosixPath(name)) != name):
        raise ValueError("unsafe_archive_path")
    # Sessions/credentials are never migration artifacts. Keep the live account
    # volume separate from any imported runtime and from its replacement (#101).
    if any(p.lower() in (".env", "credentials.toml", "settings.toml", "session", "sessions") for p in parts):
        raise ValueError("private_state_in_bundle")
    return name


def import_bundle(archive: Path, destination: Path, *, repair_image_digest=None) -> dict:
    """Validate every declared byte before installing a data-only runtime bundle.

    Hashes protect the import from corruption, not publisher authenticity. The
    imported archive is not executed; a supported app-managed launcher is still
    required. This is deliberately not a way to run arbitrary uploaded scripts.
    """
    if not archive.is_file() or archive.stat().st_size > MAX_IMPORT_BYTES:
        raise ValueError("invalid_bundle")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".qrip-runtime-", dir=destination.parent) as temp:
        staged = Path(temp) / "runtime"
        staged.mkdir(mode=0o700)
        with tarfile.open(archive, "r:*") as tar:
            members = []
            for member in tar:
                members.append(member)
                if len(members) > MAX_IMPORT_FILES:
                    raise ValueError("bundle_too_large")
            seen, total = set(), 0
            for member in members:
                name = _safe_member(member.name)
                if name in seen or not (member.isfile() or member.isdir()):
                    raise ValueError("invalid_archive_member")
                seen.add(name)
                total += member.size
                if member.size < 0 or total > MAX_IMPORT_BYTES:
                    raise ValueError("bundle_too_large")
            manifest_member = tar.getmember("manifest.json")
            if not manifest_member.isfile() or manifest_member.size > 1024 * 1024:
                raise ValueError("invalid_manifest")
            source = tar.extractfile(manifest_member)
            if source is None:
                raise ValueError("invalid_manifest")
            with source:
                manifest = json.load(source)
            if (manifest.get("format") != "qrip-apple-runtime" or manifest.get("version") != 1
                    or not isinstance(manifest.get("files"), dict)):
                raise ValueError("invalid_manifest")
            expected_platform = f"{platform.system().lower()}-{platform.machine().lower()}"
            if manifest.get("platform") != expected_platform:
                raise ValueError("bundle_platform_mismatch")
            declared = manifest["files"]
            private_names = {name for pins in APPLE_PROFILES.values() for name in pins["apple_libraries"]}
            if any(PurePosixPath(name).name in private_names for name in declared):
                raise ValueError("proprietary_library_in_runtime_bundle")
            actual = {m.name for m in members if m.isfile() and m.name != "manifest.json"}
            if set(declared) != actual or not actual:
                raise ValueError("manifest_files_mismatch")
            for name, digest in declared.items():
                _safe_member(name)
                if name == "manifest.json" or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
                    raise ValueError("invalid_manifest")
                member = tar.getmember(name)
                target = staged / name
                target.parent.mkdir(parents=True, exist_ok=True)
                checksum = hashlib.sha256()
                source = tar.extractfile(member)
                if source is None:
                    raise ValueError("invalid_archive_member")
                with source, target.open("xb") as output:
                    while chunk := source.read(1024 * 1024):
                        checksum.update(chunk)
                        output.write(chunk)
                target.chmod(0o600)
                if checksum.hexdigest() != digest:
                    raise ValueError("bundle_hash_mismatch")
            (staged / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            (staged / "manifest.json").chmod(0o600)
        if repair_image_digest is not None:
            # A self-consistent archive can still have the wrong worker or CA.
            # Verify independent application pins *before* replacing anything.
            _public_boot_inputs(staged)
            image = destination / 'base.img'
            if destination.is_symlink() or image.is_symlink():
                raise ValueError('runtime_bundle_incomplete')
            if (not (staged / 'base.img').exists() and image.is_file()
                    and _sha256_file(image) == repair_image_digest):
                # The staging directory is under the same profile. A private
                # hardlink keeps the old, verified 300+ MB image across the
                # directory swap without requiring another image-sized copy.
                try:
                    os.link(image, staged / 'base.img')
                except OSError:
                    shutil.copyfile(image, staged / 'base.img')
                    if _sha256_file(staged / 'base.img') != repair_image_digest:
                        raise ValueError('runtime_bundle_incomplete')
        # The installed directory contains no live account state. Preserve a
        # previous good bundle until the replacement has passed all hashes.
        backup = destination.with_name(destination.name + ".previous")
        if backup.exists():
            shutil.rmtree(backup)
        if destination.exists():
            destination.replace(backup)
        try:
            staged.replace(destination)
        except BaseException:
            if backup.exists() and not destination.exists():
                backup.replace(destination)
            raise
        if backup.exists():
            shutil.rmtree(backup)
    return {"files": len(declared), "bytes": total, "platform": expected_platform}


def _zip_read(archive, name, limit):
    matches = [entry for entry in archive.infolist() if entry.filename == name]
    if len(matches) != 1 or matches[0].file_size > limit or matches[0].is_dir():
        raise ValueError("invalid_package_member")
    return archive.read(matches[0])


def verify_apple_package(source: Path, destination: Path, *, abi=None, pins=None):
    """Extract only pinned native libraries; never execute or retain the APK."""
    if abi is None:
        machine = platform.machine().lower()
        abi = "arm64-v8a" if machine in ("aarch64", "arm64") else "x86_64"
    pins = APPLE_PROFILES[abi] if pins is None else pins
    if not source.is_file() or source.stat().st_size > 256 * 1024**2:
        raise ValueError("invalid_apple_package")
    files = {}
    with zipfile.ZipFile(source) as outer:
        if len(outer.infolist()) > MAX_IMPORT_FILES:
            raise ValueError("invalid_apple_package")
        if pins["apk_split"] in outer.namelist():
            base_data = _zip_read(outer, "base.apk", 128 * 1024**2)
            with zipfile.ZipFile(io.BytesIO(base_data)) as base:
                base_manifest = _zip_read(base, "AndroidManifest.xml", 5 * 1024**2)
                if hashlib.sha256(base_manifest).hexdigest() != pins["base_manifest_sha256"]:
                    raise ValueError("unsupported_apple_build")
            split = _zip_read(outer, pins["apk_split"], 128 * 1024**2)
            native = zipfile.ZipFile(io.BytesIO(split))
            expected = {pins["split_manifest_sha256"]}
        else:
            native = outer
            expected = {pins["base_manifest_sha256"], pins["split_manifest_sha256"]}
        try:
            if len(native.infolist()) > MAX_IMPORT_FILES:
                raise ValueError("invalid_apple_package")
            manifest = _zip_read(native, "AndroidManifest.xml", 5 * 1024**2)
            if hashlib.sha256(manifest).hexdigest() not in expected:
                raise ValueError("unsupported_apple_build")
            for name, checksum in pins["apple_libraries"].items():
                data = _zip_read(native, f"lib/{abi}/{name}", 128 * 1024**2)
                if (hashlib.sha256(data).hexdigest() != checksum or data[:4] != b"\x7fELF"
                        or len(data) < 20 or int.from_bytes(data[18:20], "little") != pins["elf_machine"]):
                    raise ValueError("unsupported_apple_library")
                files[name] = data
        finally:
            if native is not outer:
                native.close()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.parent.chmod(0o700)
    with TemporaryDirectory(prefix=".apple-libraries-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "libraries"
        staged.mkdir(mode=0o700)
        for name, data in files.items():
            path = staged / name
            path.write_bytes(data)
            path.chmod(0o600)
        record = {"profile": pins["profile"], "architecture": abi,
            "build": 1109, "libraries": len(files),
            "package_sha256": _sha256_file(source)}
        (staged / "verification.json").write_text(json.dumps(record, indent=2))
        (staged / "verification.json").chmod(0o600)
        previous = destination.with_name(destination.name + ".previous")
        if previous.exists():
            shutil.rmtree(previous)
        if destination.exists():
            destination.replace(previous)
        try:
            staged.replace(destination)
        except BaseException:
            if previous.exists() and not destination.exists():
                previous.replace(destination)
            raise
        if previous.exists():
            shutil.rmtree(previous)
    return record


RUNTIME_BINARIES = {
    "arm64-v8a": {
        "bin/wrapperd": "d25dc3afe0d88cc855d6aba2d620494792e0ce05def6fd7124545be6df7a0459",
        "bin/worker-launch": "c05add40eeaf5109c96f78dfbb67f10f646d7aeadf0350acecf9f7b44115ccea",
        "bin/apple-music-worker": "2163dbcd0b74737cdf93f6fe03787c518779fe2bbd8b11686b0108514510f642",
    }
}
BASE_IMAGES = {"arm64-v8a": "178e4a70e7a35e1dc7f3b5c319fb30dea8878a948d0ae7447756597871f12b7c"}
RUNTIME_CA_SHA256 = "a2b5345685fc99558464b184c2ee1a611e8f69fa7c0c04a469732c7deda1ac88"


def _sha256_file(path):
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            checksum.update(chunk)
    return checksum.hexdigest()


def bundled_archive(resources):
    """Verify app-resource integrity before reusing the guarded bundle importer.

    Publisher trust comes from the signed application, not a mutable sidecar
    hash. Boot assets are independently checked against compiled pins (#104).
    """
    resources = Path(resources)
    manifest_path, archive = resources / "manifest.json", resources / "runtime.tar.gz"
    if (manifest_path.is_symlink() or not manifest_path.is_file() or manifest_path.stat().st_size > 65536
            or archive.is_symlink() or not archive.is_file()):
        raise ValueError("bundled_runtime_invalid")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    machine = platform.machine().lower()
    machine = "arm64" if machine in ("arm64", "aarch64") else machine
    expected = f"{platform.system().lower()}-{machine}"
    if (not isinstance(manifest, dict) or type(manifest.get("schema")) is not int or manifest["schema"] != 1
            or manifest.get("archive") != "runtime.tar.gz" or manifest.get("platform") != expected
            or type(manifest.get("size")) is not int or not 0 < manifest["size"] <= MAX_IMPORT_BYTES
            or not isinstance(manifest.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", manifest["sha256"])
            or archive.stat().st_size != manifest["size"] or _sha256_file(archive) != manifest["sha256"]):
        raise ValueError("bundled_runtime_invalid")
    return archive


async def _file_task(function, *args):
    # An API cancellation must not release a filesystem lock while its worker
    # thread can still publish/replace the installed bundle or boot assets.
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except BaseException:
            break
    if cancelled:
        # Repeated cancel/shutdown requests must not cancel the join itself:
        # the underlying disk thread cannot be interrupted safely (#145).
        try:
            task.result()
        except BaseException:
            pass
        raise asyncio.CancelledError()
    return task.result()


def _public_boot_inputs(bundle):
    machine = platform.machine().lower()
    abi = "arm64-v8a" if machine in ("arm64", "aarch64") else "x86_64"
    pins = APPLE_PROFILES[abi]
    if abi not in RUNTIME_BINARIES:
        raise ValueError("runtime_architecture_unverified")
    expected = {**RUNTIME_BINARIES[abi],
        **{f"android-system/{name}": digest for name, digest in pins["android_system"].items()}}
    for name, checksum in expected.items():
        path = bundle / name
        if path.is_symlink() or not path.is_file() or _sha256_file(path) != checksum:
            raise ValueError("runtime_bundle_incomplete")
    certificate = bundle / "ca-certificates.crt"
    if (certificate.is_symlink() or not certificate.is_file() or certificate.stat().st_size > 2 * 1024**2
            or _sha256_file(certificate) != RUNTIME_CA_SHA256
            or b"-----BEGIN CERTIFICATE-----" not in certificate.read_bytes()):
        raise ValueError("runtime_ca_bundle_invalid")
    return abi, pins, certificate


def assemble_boot_assets(bundle, libraries, output):
    """Assemble pinned files only. Never mount a host home or live account data."""
    abi, pins, certificate = _public_boot_inputs(bundle)
    for name, checksum in pins["apple_libraries"].items():
        path = libraries / name
        if path.is_symlink() or not path.is_file() or _sha256_file(path) != checksum:
            raise ValueError("apple_package_required")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".boot-assets-", dir=output.parent) as temporary:
        staged = Path(temporary) / "assets"
        staged.mkdir(mode=0o700)
        for name in ("wrapperd", "worker-launch"):
            target = staged / name
            shutil.copyfile(bundle / "bin" / name, target)
            target.chmod(0o600)
        rootfs = staged / "rootfs"
        for name in pins["android_system"]:
            target = rootfs / "system" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(bundle / "android-system" / name, target)
            target.chmod(0o755 if name.startswith("bin/") else 0o644)
        for name in pins["apple_libraries"]:
            target = rootfs / "system/lib64" / name
            shutil.copyfile(libraries / name, target)
            target.chmod(0o644)
        target = rootfs / "system/bin/apple-music-worker"
        shutil.copyfile(bundle / "bin/apple-music-worker", target)
        target.chmod(0o755)
        for name in ("proc", "dev", "tmp", "data/data/com.apple.android.music/files/mpl_db", "etc/ssl/certs"):
            (rootfs / name).mkdir(parents=True, exist_ok=True)
        (rootfs / "tmp").chmod(0o1777)
        shutil.copyfile(certificate, rootfs / "etc/ssl/certs/ca-certificates.crt")
        metadata = {"architecture": abi, "profile": pins["profile"],
            "context_profile": pins["profile"], "context_supported": True}
        (rootfs / "worker-profile.json").write_text(json.dumps(metadata))
        from macos_runtime_support import publish_assets
        publish_assets(staged, output)
    return {"architecture": abi, "linux_architecture": "aarch64" if abi == "arm64-v8a" else "x86_64"}


def guest_bootstrap(port, dns):
    """Fixed application code; imported archives may not provide provisioning scripts."""
    if not isinstance(port, int) or not 0 < port < 65536:
        raise ValueError("invalid_port")
    ipaddress.ip_address(dns)
    return f'''set -eu
if ! command -v setcap >/dev/null 2>&1; then
  sudo apt-get update -qq
  sudo apt-get install -y --no-install-recommends libcap2-bin
fi
sudo install -d -o "$(id -u)" -g "$(id -g)" -m 700 /opt/qrip-wrapper /var/lib/qrip-wrapper
install -m 755 /mnt/qrip-runtime/wrapperd /opt/qrip-wrapper/wrapperd
sudo install -m 755 /mnt/qrip-runtime/worker-launch /usr/local/bin/qrip-wrapper-worker-launch
sudo setcap cap_sys_admin,cap_sys_chroot=ep /usr/local/bin/qrip-wrapper-worker-launch
cp -R /mnt/qrip-runtime/rootfs/system /var/lib/qrip-wrapper/
cp -R /mnt/qrip-runtime/rootfs/etc /var/lib/qrip-wrapper/
cp /mnt/qrip-runtime/rootfs/worker-profile.json /var/lib/qrip-wrapper/worker-profile.json
mkdir -p /var/lib/qrip-wrapper/proc /var/lib/qrip-wrapper/dev /var/lib/qrip-wrapper/tmp /var/lib/qrip-wrapper/data/data/com.apple.android.music/files/mpl_db
chmod 1777 /var/lib/qrip-wrapper/tmp
chmod 700 /var/lib/qrip-wrapper/data/data/com.apple.android.music/files
mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/qrip-wrapper-live.service" <<'UNIT'
[Unit]
Description=Qrip local Apple Music runtime
After=network.target
[Service]
Type=simple
Environment=WRAPPER_HOST=127.0.0.1
Environment=WRAPPER_PORT={port}
Environment=WRAPPER_ARCH=arm64-v8a
Environment=WRAPPER_LAUNCHER=/usr/local/bin/qrip-wrapper-worker-launch
Environment=WRAPPER_ROOTFS=/var/lib/qrip-wrapper
Environment=WRAPPER_DNS={dns}
ExecStart=/opt/qrip-wrapper/wrapperd
Restart=on-failure
KillMode=control-group
[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now qrip-wrapper-live.service
'''.encode()


class AppleRuntime:
    def __init__(self, *, env=None):
        self.env = dict(os.environ if env is None else env)
        self.url = loopback_url(self.env.get("QRIP_WRAPPER_URL", "http://127.0.0.1:18080"))
        data = self.env.get("QRIP_DATA_DIR") or click.get_app_dir("Qrip")
        self.bundle_path = Path(data) / "apple-runtime" / "installed"
        self.library_path = Path(data) / "apple-runtime" / "apple-libraries"
        self._lock = asyncio.Lock()
        self._state = {"state": "stopped", "code": "runtime_not_started", "progress": 0}
        self._owned_vm = False
        self._owned_service = False
        self._prepare_task = None
        self._image_spec = DEBIAN
        self._image_pinned = False
        self._download_cancelled = threading.Event()
        self._existing_guest = False
        self._recovered_instance = None
        self._environment_action = None
        self._effective_home = None
        self._native_verified = False
        self._macos_setup = {}
        from macos_runtime_rebuild import ManagedRebuild
        self._rebuilder = ManagedRebuild(self)

    def _managed_context(self, config):
        _, configured, instance, service = config
        homes = [Path(configured), Path(self._effective_home or configured)]
        if any(not home.is_absolute() or '..' in home.parts or home.resolve() == Path('/') for home in homes):
            raise ValueError('runtime_home_invalid')
        return {'configured_home': str(homes[0].resolve()), 'home': str(homes[1].resolve()),
            'instance': instance, 'service': service}

    def _write_managed(self, record, *, only_missing=False):
        path = self.bundle_path.parent / 'managed-vm.json'
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = path.with_name('.managed-' + os.urandom(16).hex())
        try:
            with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as output:
                json.dump(record, output)
                output.flush()
                os.fsync(output.fileno())
            if only_missing:
                os.link(temporary, path)  # Never replace another receipt during recovery.
            else:
                temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def _new_managed(self, config):
        record = {'schema': 1, **self._managed_context(config), 'owner': os.urandom(32).hex(),
            'bootstrap_complete': False}
        directory = Path(record['home']) / record['instance']
        if directory.exists() or directory.is_symlink():
            raise ValueError('runtime_owner_conflict')
        self._write_managed(record)
        return record

    def _matches_vm(self, record):
        directory = Path(record['home']) / record['instance']
        config = directory / 'lima.yaml'
        return (not directory.is_symlink() and directory.is_dir() and not config.is_symlink()
            and config.is_file() and config.stat().st_size < 2 * 1024**2
            and ('Qrip managed runtime ' + record['owner']) in config.read_text())

    def _stamp_new_vm(self, record):
        # The generated Lima config carries this nonce too: even a same-name
        # directory created by someone else during start must not be claimed.
        if not self._matches_vm(record):
            return
        owner = Path(record['home']) / record['instance'] / '.qrip-managed-owner'
        if owner.is_symlink():
            return
        if not owner.exists():
            with os.fdopen(os.open(owner, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as output:
                output.write(record['owner'])

    def _resume_pending_stamp(self, config):
        # A hard exit during "start --name" can happen before the finally
        # block stamps the new directory. This applies to the first install
        # too, but only if the generated config and private nonce both match.
        root = self.bundle_path.parent
        if not self._rebuilder.pending_install() and not (root / 'managed-vm.json').is_file():
            return
        context = self._managed_context(config)
        directory = Path(context['home']) / context['instance']
        stamp = directory / '.qrip-managed-owner'
        if stamp.exists() or stamp.is_symlink():
            return
        paths = [root / 'managed-vm.json', root / 'managed-vm.yaml', directory / 'lima.yaml']
        if directory.is_symlink() or any(p.is_symlink() or not p.is_file() or
                p.stat().st_size > 2 * 1024**2 or p.stat().st_uid != os.getuid() for p in paths):
            raise RuntimeError('runtime_ownership_failed')
        record = json.loads(paths[0].read_text())
        if (not isinstance(record, dict) or record.get('schema') != 1
                or record.get('bootstrap_complete') is not False
                or any(record.get(k) != v for k, v in context.items())
                or not isinstance(record.get('owner'), str) or not re.fullmatch('[a-f0-9]{64}', record['owner'])
                or paths[1].read_bytes() != paths[2].read_bytes() or not self._matches_vm(record)):
            raise RuntimeError('runtime_ownership_failed')
        self._stamp_new_vm(record)

    def _managed_record(self, config):
        path = self.bundle_path.parent / 'managed-vm.json'
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
                return None
            record = json.loads(path.read_text())
            if (record.get('schema') != 1 or type(record.get('bootstrap_complete')) is not bool
                    or not isinstance(record.get('owner'), str) or not re.fullmatch('[a-f0-9]{64}', record['owner'])
                    or any(record.get(key) != value for key, value in self._managed_context(config).items())
                    or not self._matches_vm(record)):
                return None
            owner = Path(record['home']) / record['instance'] / '.qrip-managed-owner'
            if owner.is_symlink() or not owner.is_file() or owner.stat().st_size != 64 or owner.read_text() != record['owner']:
                return None
            return record
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def _set(self, state, code, progress=0, *, retryable=None, download=None):
        self._state = {"state": state, "code": code, "progress": progress}
        if download:
            self._state['download'] = dict(download)
        if type(retryable) is bool:
            self._state['retryable'] = retryable
        if self._environment_action:
            self._state['environment_action'] = self._environment_action
        return dict(self._state)

    async def _probe(self):
        from apple_runtime_probe import probe_native
        self._native_verified = await probe_native(self.url, previously_verified=self._native_verified)
        return self._native_verified

    def _platform_supported(self):
        system = platform.system()
        if system == "Darwin":
            try:
                major = int(platform.mac_ver()[0].split(".")[0])
            except (ValueError, IndexError):
                return False
            return major >= 13 and platform.machine().lower() in ("arm64", "aarch64")
        return system == "Linux"  # Linux may use a preconfigured local service.

    def _lima(self):
        binary = self.env.get("QRIP_LIMA_BINARY")
        home = self.env.get("QRIP_LIMA_HOME") or str(self.bundle_path.parent / "lima")
        if not binary and self.env.get("QRIP_RUNTIME_RESOURCES"):
            bundled = Path(self.env["QRIP_RUNTIME_RESOURCES"]) / "lima/bin/limactl"
            if bundled.is_file():
                binary = str(bundled)
        instance = self.env.get("QRIP_LIMA_INSTANCE", "wrapper" if self.env.get("QRIP_LIMA_HOME")
            else self._recovered_instance or "qrip-apple")
        service = self.env.get("QRIP_LIMA_SERVICE", "qrip-wrapper-live.service")
        if (not binary or not home or not Path(binary).is_file()
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", instance)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,120}\.service", service)):
            return None
        return binary, home, instance, service

    async def _command(self, *args, timeout=30, input=None, stage=None):
        config = self._lima()
        if config is None:
            raise RuntimeError("runtime_not_configured")
        binary, home, _, _ = config
        # macOS UNIX socket paths are limited to 104 bytes. App data or test
        # directories can exceed that before Lima adds its socket suffix.
        if platform.system() == "Darwin" and len(os.fsencode(home + "/" + config[2] + "/ssh.sock.1234567890123456")) >= 104:
            target = Path(home).absolute()
            target.mkdir(parents=True, exist_ok=True, mode=0o700)
            short_parent = Path.home() / ".qrip" / "vm"
            short_parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            short_parent.chmod(0o700)
            short = short_parent / hashlib.sha256(str(target).encode()).hexdigest()[:10]
            # Lima resolves symlinks before checking socket length; use a
            # dedicated real short home rather than a symlink alias. Never
            # relocate an existing user VM or its account disk implicitly.
            if any(child.is_dir() and child.name != "_config" for child in target.iterdir()):
                raise RuntimeError("runtime_existing_home_too_long")
            if short.is_symlink():
                if short.resolve() != target.resolve():
                    raise RuntimeError("runtime_alias_mismatch")
                short.unlink()
            short.mkdir(mode=0o700, exist_ok=True)
            short.chmod(0o700)
            home = str(short)
        env = {**self.env, "LIMA_HOME": home, "PATH": str(Path(binary).parent) + os.pathsep + self.env.get("PATH", os.defpath)}
        self._effective_home = home
        # Keep secrets out of child process environments that do not need them.
        for key in ("QRIP_API_TOKEN", "QRIP_APPLE_API_TOKEN"):
            env.pop(key, None)
        from macos_runtime_support import STAGES, failure_reason
        stage = stage or self._macos_setup.get('stage', 'management')
        stage = stage if stage in STAGES else 'management'
        try:
            process = await asyncio.create_subprocess_exec(binary, *args, env=env,
                stdin=asyncio.subprocess.PIPE if input is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except OSError:
            self._remember_command({'stage': stage, 'state': 'unavailable'})
            raise RuntimeError('runtime_command_unavailable') from None
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(input), timeout)
        except BaseException as error:
            if process.returncode is None:
                process.kill()
                await process.wait()
            if isinstance(error, asyncio.TimeoutError):
                self._remember_command({'stage': stage, 'state': 'timeout'})
            raise
        if process.returncode:
            self._remember_command({'stage': stage, 'state': 'failed', 'exit_code': process.returncode,
                'reason': failure_reason(stderr)})
            raise RuntimeError("runtime_command_failed")
        if len(stdout) > 1024 * 1024:
            self._remember_command({'stage': stage, 'state': 'failed', 'reason': 'other'})
            raise RuntimeError("runtime_response_too_large")
        self._remember_command({'stage': stage, 'state': 'completed', 'exit_code': 0})
        return stdout.decode("utf-8", "replace")

    def _remember_command(self, result):
        self._macos_setup['command'] = result
        if result['state'] != 'completed':
            failures = self._macos_setup.setdefault('failures', [])
            failures.append(result)
            if len(failures) > 4:
                failures[:] = [failures[0], *failures[-3:]]

    async def _wait_guest_boot(self, instance):
        from macos_runtime_support import BOOT_WAIT
        self._macos_setup['stage'] = 'guest_boot'
        self._set('preparing', 'runtime_waiting_guest_boot', 55)
        await self._command('shell', instance, 'sh', '-s', input=BOOT_WAIT, timeout=1200)

    async def _wait_guest_ready(self, instance):
        from macos_runtime_support import CONNECTION_REASONS, GUEST_READY
        self._macos_setup['stage'] = 'guest_ready'
        self._set('preparing', 'runtime_waiting_guest_services', 70)
        for attempt in range(1, 13):
            self._macos_setup['ready_attempts'] = attempt
            try:
                await self._command('shell', instance, 'sh', '-s', input=GUEST_READY, timeout=5, stage='guest_ready')
                return
            except (RuntimeError, asyncio.TimeoutError):
                last = self._macos_setup.get('command', {})
                if (last.get('stage') == 'guest_ready' and last.get('state') == 'failed'
                        and last.get('exit_code') == 255 and last.get('reason') in ('connection_reset', 'connection_closed')):
                    self._macos_setup['broken_connections'] = self._macos_setup.get('broken_connections', 0) + 1
                if attempt == 12 or (last.get('state') != 'timeout' and last.get('reason') not in CONNECTION_REASONS):
                    raise
                await asyncio.sleep(1)

    async def _collect_service_failure(self, instance, service):
        from apple_session_lifecycle import SERVICE_SCRIPT, parse_service_snapshot
        # Keep the actual failing command even if the read-only diagnostic fails.
        primary = self._macos_setup.get('command')
        try:
            output = await self._command('shell', instance, 'sh', '-s', '--', 'user', service,
                input=SERVICE_SCRIPT, timeout=2, stage='service_diagnostics')
            self._macos_setup['service'] = parse_service_snapshot(output)
        except Exception:
            self._macos_setup['service'] = {'observation': 'unavailable'}
        finally:
            if primary is not None:
                self._macos_setup['command'] = primary

    async def _check_boot_share(self, instance):
        from macos_runtime_support import share_script
        self._macos_setup['stage'] = 'share_check'
        script = await _file_task(share_script, self.bundle_path.parent / 'boot-assets')
        result = (await self._command('shell', instance, 'python3', '-', input=script, stage='share_check')).strip()
        result = result if result in ('matched', 'missing', 'mismatch') else 'mismatch'
        self._macos_setup['share'] = result
        return result == 'matched'

    def _require_unfinished_owner(self, record, config):
        if record is None or record.get('bootstrap_complete') is not False or self._managed_record(config) != record:
            self._macos_setup['recovery'] = 'blocked'
            raise RuntimeError('runtime_ownership_failed')

    async def _recover_boot_share(self, record, config):
        _, _, instance, _ = config
        self._macos_setup['stage'] = 'share_restart'
        self._require_unfinished_owner(record, config)
        self._macos_setup['recovery'] = 'restarting'
        self._set('preparing', 'runtime_recovering_share', 60)
        await self._command('stop', instance, timeout=90)
        self._require_unfinished_owner(record, config)
        self._owned_vm = True
        await self._command('start', '--tty=false', '--timeout=20m', instance, timeout=1230)
        await self._wait_guest_boot(instance)
        if not await self._check_boot_share(instance):
            raise RuntimeError('runtime_shared_assets_failed')
        self._macos_setup['recovery'] = 'restarted'

    async def status(self):
        if self._lock.locked() or (self._prepare_task is not None and not self._prepare_task.done()):
            return dict(self._state)
        if await self._probe():
            return self._set("ready", "runtime_ready", 100)
        if not self._platform_supported():
            code = "windows_setup_unverified" if platform.system() == "Windows" else "system_not_supported"
            return self._set("unsupported", code)
        if self._state["state"] in ("failed", "needs_package") or self._state['code'] == 'macos_component_verified':
            return dict(self._state)
        if self._lima() is not None:
            return self._set("stopped", "runtime_stopped")
        return self._set("needs_package", "runtime_launcher_required" if self.bundle_path.exists() else "runtime_bundle_required")

    async def begin_prepare(self, *, repair=False):
        """HTTP entry point: do not keep a renderer request open during VM boot."""
        if self._lock.locked() or (self._prepare_task is not None and not self._prepare_task.done()):
            return dict(self._state)
        self._set("preparing", "checking_runtime", 10)
        self._prepare_task = asyncio.create_task(self._prepare_background(repair=repair))
        return dict(self._state)

    async def _prepare_background(self, *, repair=False, automatic=False):
        self._download_cancelled.clear()
        self._existing_guest = False
        try:
            if repair:
                return await self.repair()
            state = await self._prepare_once()
            if automatic and self._existing_guest and state.get('state') == 'failed':
                state = await self._rebuilder.recover(state)
            return state
        except asyncio.CancelledError:
            # Explicit cancellation is a way out of a wedged start, never
            # evidence of corruption or consent to erase the account (#145).
            if (self._existing_guest and not self._rebuilder.active and not self._rebuilder.removed
                    and self._macos_setup.get('stage') in ('vm_start', 'guest_ready', 'service_start', 'health')):
                self._set('failed', 'runtime_prepare_interrupted', retryable=False)
            else:
                self._set("stopped", "runtime_cancelled")
            raise
        except Exception:
            return self._set("failed", "runtime_start_failed")

    async def _ensure_public_bundle(self):
        if not self.bundle_path.exists() and self.env.get('QRIP_RUNTIME_RESOURCES'):
            try:
                await self._install_bundled()
            except Exception:
                raise WindowsSetupError('bundled_runtime_invalid') from None

    def _assemble_boot_assets(self, output):
        # A completed VM does not use this path. Recover an unfinished install
        # from the local app archive once, never by fetching an image or by
        # replacing private Apple libraries, a broken share or the guest disk.
        try:
            return assemble_boot_assets(self.bundle_path, self.library_path, output)
        except ValueError as error:
            if (str(error) not in ('runtime_bundle_incomplete', 'runtime_ca_bundle_invalid')
                    or not self.env.get('QRIP_RUNTIME_RESOURCES')):
                raise
        try:
            archive = bundled_archive(self.env['QRIP_RUNTIME_RESOURCES'])
            import_bundle(archive, self.bundle_path, repair_image_digest=self._image_spec['sha256'])
        except (OSError, ValueError, KeyError, TypeError, tarfile.TarError):
            raise ValueError('runtime_bundle_incomplete') from None
        return assemble_boot_assets(self.bundle_path, self.library_path, output)

    def _image_progress(self, detail):
        total = detail.get('total') or 1
        pct = min(19, int(19 * detail.get('received', 0) / total))
        self._set('preparing', 'macos_downloading_image', 36 + pct, download=detail)

    async def _ensure_creation_inputs(self):
        """A running or previously created guest never needs its source image."""
        await self._ensure_public_bundle()
        base = self.bundle_path / 'base.img'
        if self.bundle_path.is_symlink() or base.is_symlink() or not self.bundle_path.is_dir():
            raise WindowsSetupError('bundled_runtime_invalid')
        # Reuse the pristine image in pre-1.4 installations even with no network.
        local_digest = await _file_task(_sha256_file, base) if base.is_file() else None
        if local_digest == self._image_spec['sha256']:
            return base, self._image_spec['sha256']
        cache = self.bundle_path.parent / 'downloads'
        if not self._image_pinned:
            self._image_spec = await _file_task(partial(select_component, 'debian', DEBIAN, cache, installed_sha=local_digest,
                cancelled=self._download_cancelled, notify=self._image_progress))
            self._image_pinned = True
        spec = self._image_spec
        if local_digest == spec['sha256']:
            return base, local_digest
        image = await _file_task(partial(verified_download, spec, cache / spec['url'].rsplit('/', 1)[1],
            cancelled=self._download_cancelled, notify=self._image_progress))
        if self._download_cancelled.is_set():
            raise WindowsSetupError('runtime_cancelled')
        # Keep the old managed-vm.yaml path without storing a second image.
        # Both entries are in one profile. Lima owns its imported disk.
        try:
            image.replace(base)
        except OSError:
            raise WindowsSetupError('component_download_failed', download={
                'component': 'debian', 'stage': 'importing', 'version': spec['version'], 'reason': 'io'}) from None
        return base, spec['sha256']

    async def import_component(self, path):
        if self._lock.locked() or (self._prepare_task and not self._prepare_task.done()):
            return dict(self._state)
        if self._state.get('download', {}).get('component') != 'debian' or self._state.get('state') != 'failed':
            return dict(self._state)
        async with self._lock:
            spec = self._image_spec
            detail = dict(component='debian', version=spec['version'], stage='importing', source='manual')
            self._download_cancelled.clear()
            self._set('preparing', 'macos_component_verifying', 35, download=detail)
            target = self.bundle_path.parent / 'downloads' / spec['url'].rsplit('/', 1)[1]
            try:
                await _file_task(partial(import_component, spec, path, target, cancelled=self._download_cancelled))
            except WindowsSetupError as exc:
                if str(exc) == 'runtime_cancelled':
                    return self._set('stopped', 'runtime_cancelled')
                return self._set('failed', str(exc), download={**detail, **(exc.download or {})})
            self._image_pinned = True
            return self._set('stopped', 'macos_component_verified', 100)

    async def _install_bundled(self):
        self._set("preparing", "checking_bundled_runtime", 15)
        archive = await _file_task(bundled_archive, self.env["QRIP_RUNTIME_RESOURCES"])
        self._set("preparing", "installing_bundled_runtime", 20)
        await _file_task(import_bundle, archive, self.bundle_path)

    async def repair(self):
        """First reconnect the managed slot; repair never discards a guest."""
        if self._lock.locked():
            return dict(self._state)
        if self._rebuilder._default_slot(self._lima()):
            return await self._prepare_once()
        async with self._lock:
            if not self._platform_supported():
                return self._set("unsupported", "system_not_supported")
            if not self.env.get('QRIP_RUNTIME_RESOURCES'):
                return self._set('needs_package', 'runtime_bundle_required')
            try:
                await self._install_bundled()
            except Exception:
                return self._set('failed', 'bundled_runtime_invalid')
            return self._set('stopped', 'runtime_repaired', 100)

    async def prepare(self, *, automatic=False):
        # The first caller owns cancellation; concurrent status/restore clients
        # only join. Rebuilding re-enters on the registered task, never joins itself.
        task = self._prepare_task
        if task is asyncio.current_task():
            return await self._prepare_once()
        if task is not None and not task.done():
            await asyncio.shield(task)
            return dict(self._state)
        if self._lock.locked():
            return dict(self._state)
        self._download_cancelled.clear()
        self._prepare_task = asyncio.create_task(self._prepare_background(automatic=automatic))
        return await self._prepare_task

    async def _prepare_once(self):
        if self._lock.locked():
            return dict(self._state)
        async with self._lock:
            self._macos_setup = {}
            self._environment_action = None
            self._set("preparing", "checking_runtime", 10)
            if await self._probe() and not self._rebuilder.receipt.exists():
                self._environment_action = 'existing'
                return self._set("ready", "runtime_ready", 100)
            if not self._platform_supported():
                return self._set("unsupported", "windows_setup_unverified" if platform.system() == "Windows" else "system_not_supported")
            config = self._lima()
            if config is None:
                try:
                    await self._ensure_public_bundle()
                except WindowsSetupError as exc:
                    return self._set('failed', str(exc))
                return self._set("needs_package", "runtime_launcher_required" if self.bundle_path.exists() else "runtime_bundle_required")
            _, _, instance, service = config
            try:
                self._macos_setup['stage'] = 'vm_list'
                self._set("preparing", "starting_runtime", 30)
                try:
                    output = await self._command("list", "--json")
                    instances = [json.loads(line) for line in output.splitlines() if line.strip()]
                except (RuntimeError, ValueError):
                    raise RuntimeError("runtime_status_failed") from None
                # Finish a committed removal before reusing the single slot.
                # Failure must block creation, including after a hard exit.
                await _file_task(self._rebuilder.resume, config)
                config, details = self._rebuilder.existing_slot(config, instances)
                _, _, instance, service = config
                recovered = self._rebuilder._orphan_record(config) if details is not None else None
                record = self._managed_record(config) or recovered
                self._existing_guest = details is not None and bool((record or {}).get('bootstrap_complete'))
                if details is not None:
                    self._environment_action = ('recovered' if recovered else
                        'continued' if record and not self._existing_guest else
                        'resumed' if details.get('status') == 'Stopped' else 'existing')
                if details is None:
                    await self._ensure_public_bundle()
                    if not self.bundle_path.exists():
                        return self._set("needs_package", "runtime_bundle_required")
                    self._macos_setup['stage'] = 'assets'
                    self._set("preparing", "checking_bundle", 35)
                    try:
                        assets = self.bundle_path.parent / "boot-assets"
                        architecture = await _file_task(self._assemble_boot_assets, assets)
                    except ValueError as error:
                        code = str(error)
                        if code not in ("apple_package_required", "runtime_architecture_unverified", "runtime_boot_assets_invalid"):
                            code = "invalid_runtime_bundle"
                        return self._set("needs_package" if code == "apple_package_required" else "failed", code)
                    image_path, image_digest = await self._ensure_creation_inputs()
                    port = urlsplit(self.url).port
                    config_path = self.bundle_path.parent / "managed-vm.yaml"
                    managed = self._new_managed(config)
                    vm_config = {
                        "message": "Qrip managed runtime " + managed['owner'],
                        "vmType": "vz", "arch": architecture["linux_architecture"],
                        "cpus": 2, "memory": "3GiB", "disk": "12GiB", "mountType": "virtiofs",
                        "images": [{"location": str(image_path.resolve()),
                            "arch": architecture["linux_architecture"], "digest": "sha256:" + image_digest}],
                        "mounts": [{"location": str(assets.resolve()), "mountPoint": "/mnt/qrip-runtime", "writable": False}],
                        "containerd": {"system": False, "user": False},
                        "portForwards": [{"guestIP": "127.0.0.1", "guestPort": port,
                            "hostIP": "127.0.0.1", "hostPort": port},
                            {"guestIP": "0.0.0.0", "guestPortRange": [1, 65535], "proto": "any", "ignore": True}],
                    }
                    config_path.write_text(json.dumps(vm_config, indent=2))
                    config_path.chmod(0o600)
                    self._macos_setup['stage'] = 'vm_start'
                    self._set("preparing", "runtime_waiting_guest_boot", 50)
                    self._owned_vm = True
                    self._environment_action = 'created'
                    try:
                        await self._command("start", "--tty=false", "--timeout=20m", "--name=" + instance, str(config_path), timeout=1230)
                    finally:
                        self._stamp_new_vm(managed)
                    if self._managed_record(config) is None:
                        raise RuntimeError('runtime_ownership_failed')
                else:
                    # A stopped, unfinished Lima guest may need its read-only
                    # mount directory back before Lima can start at all.
                    if record is not None and not record['bootstrap_complete']:
                        self._require_unfinished_owner(record, config)
                        self._macos_setup['stage'] = 'assets'
                        self._set('preparing', 'checking_bundle', 35)
                        try:
                            await _file_task(self._assemble_boot_assets, self.bundle_path.parent / 'boot-assets')
                        except ValueError as error:
                            code = str(error) if str(error) in ('apple_package_required', 'runtime_boot_assets_invalid') else 'invalid_runtime_bundle'
                            return self._set('needs_package' if code == 'apple_package_required' else 'failed', code)
                        self._require_unfinished_owner(record, config)
                    if details.get("status") != "Running":
                        self._macos_setup['stage'] = 'vm_start'
                        self._owned_vm = True
                        await self._command("start", "--tty=false", "--timeout=20m", instance, timeout=1230)
                managed = self._managed_record(config)
                if managed is not None and not managed['bootstrap_complete']:
                    self._require_unfinished_owner(managed, config)
                    await self._wait_guest_boot(instance)
                    if not await self._check_boot_share(instance):
                        await self._recover_boot_share(managed, config)
                    self._require_unfinished_owner(managed, config)
                    self._macos_setup['stage'] = 'guest_install'
                    self._set("preparing", "installing_runtime", 65)
                    await self._command("shell", instance, "sh", "-s", input=guest_bootstrap(urlsplit(self.url).port,
                        self.env.get("QRIP_WRAPPER_DNS", "192.168.5.2")), timeout=300)
                    self._write_managed({**managed, 'bootstrap_complete': True})
                    self._owned_service = True
                # Do not stop an already-running service on shutdown, even if
                # its health probe is slow or temporarily unavailable.
                await self._wait_guest_ready(instance)
                self._macos_setup['stage'] = 'service_start'
                try:
                    await self._command("shell", instance, "systemctl", "--user", "is-active", "--quiet", service)
                except RuntimeError:
                    self._owned_service = True
                    try:
                        await self._command("shell", instance, "systemctl", "--user", "start", service)
                    except RuntimeError:
                        root = self.env.get("QRIP_WRAPPER_GUEST_ROOT", "")
                        dns = self.env.get("QRIP_WRAPPER_DNS", "192.168.5.2")
                        if not re.fullmatch(r"/[A-Za-z0-9_./-]{1,240}", root) or ".." in PurePosixPath(root).parts:
                            raise
                        ipaddress.ip_address(dns)
                        await self._command("shell", instance, "systemd-run", "--user", "--unit=" + service.removesuffix(".service"),
                            "--collect", "--property=Restart=on-failure", "--property=KillMode=control-group",
                            "--setenv=WRAPPER_HOST=127.0.0.1", "--setenv=WRAPPER_PORT=" + str(urlsplit(self.url).port),
                            "--setenv=WRAPPER_ARCH=" + ("arm64-v8a" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"),
                            "--setenv=WRAPPER_LAUNCHER=/usr/local/bin/qrip-wrapper-worker-launch",
                            "--setenv=WRAPPER_ROOTFS=" + root + "/rootfs", "--setenv=WRAPPER_DNS=" + dns,
                            root + "/source/target/release/wrapperd")
                self._macos_setup['stage'] = 'health'
                self._set("preparing", "checking_runtime", 80)
                for _ in range(20):
                    if await self._probe():
                        if recovered:
                            if self._rebuilder._orphan_record(config) != recovered:
                                raise RuntimeError('runtime_ownership_failed')
                            self._write_managed({k: v for k, v in recovered.items() if k != 'recovered'},
                                only_missing=True)
                        return self._set("ready", "runtime_ready", 100)
                    await asyncio.sleep(0.5)
            except WindowsSetupError as error:
                if str(error) == 'runtime_cancelled':
                    return self._set('stopped', 'runtime_cancelled')
                return self._set('failed', str(error), download=error.download)
            except (Exception, asyncio.TimeoutError) as error:
                if self._macos_setup.get('stage') in ('service_start', 'health'):
                    await self._collect_service_failure(instance, service)
                code = {'vm_list': 'runtime_vm_inspection_failed', 'vm_start': 'runtime_vm_start_failed',
                    'guest_boot': 'runtime_guest_boot_incomplete', 'guest_ready': 'runtime_guest_not_ready', 'assets': 'runtime_boot_assets_invalid',
                    'share_check': 'runtime_shared_assets_failed', 'share_restart': 'runtime_share_recovery_failed',
                    'guest_install': 'runtime_guest_install_failed', 'service_start': 'runtime_service_start_failed',
                    'health': 'runtime_health_failed'}.get(
                        self._macos_setup.get('stage'), 'runtime_start_failed')
                if str(error) == 'runtime_ownership_failed':
                    self._environment_action = 'conflict'
                if str(error) in ('runtime_shared_assets_failed', 'runtime_ownership_failed', 'runtime_rebuild_cleanup_pending'):
                    code = str(error)
                from macos_runtime_support import RESTORE_TRANSIENT
                reason = self._macos_setup.get('command', {}).get('reason')
                retryable = code in RESTORE_TRANSIENT | {'runtime_health_failed', 'runtime_start_failed'} and reason not in ('permission', 'disk_full', 'missing_file', 'service_missing') and code != 'runtime_rebuild_cleanup_pending'
                return self._set("failed", code, retryable=retryable)
            await self._collect_service_failure(instance, service)
            return self._set("failed", "runtime_health_failed")

    async def import_runtime(self, path):
        if self._lock.locked():
            return dict(self._state)
        async with self._lock:
            self._set("preparing", "checking_bundle", 20)
            try:
                # Cancellation must not release the lock while its file-copy
                # thread is still able to publish into the installed path.
                await _file_task(import_bundle, Path(path).expanduser(), self.bundle_path)
            except Exception:
                return self._set("failed", "invalid_runtime_bundle")
            if self._lima() is not None:
                return self._set("stopped", "runtime_stopped")
            return self._set("needs_package", "runtime_launcher_required")

    async def import_package(self, path):
        if self._lock.locked():
            return dict(self._state)
        async with self._lock:
            self._set("preparing", "checking_apple_package", 20)
            try:
                await _file_task(verify_apple_package, Path(path).expanduser(), self.library_path)
            except Exception:
                return self._set("failed", "invalid_apple_package")
            # Package import never replaces live worker files or an account.
            if await self._probe():
                return self._set("ready", "apple_package_verified", 100)
            return self._set("stopped" if self._lima() is not None else "needs_package", "apple_package_verified", 100)

    async def diagnostics(self):
        from macos_runtime_support import sanitize
        status = await self.status()
        package = self.library_path / "verification.json"
        try:
            verified = json.loads(package.read_text())
            verified = {key: verified[key] for key in ("profile", "architecture", "build", "libraries")}
        except (OSError, ValueError, KeyError):
            verified = None
        return {"schema_version": 1, "system": platform.system(),
            "architecture": platform.machine(), "python_version": platform.python_version(),
            "runtime": status, "managed_launcher_configured": self._lima() is not None,
            "imported_runtime_present": self.bundle_path.exists(), "apple_package": verified,
            "macos_setup": sanitize({**self._macos_setup, 'rebuild': self._rebuilder.diagnostic()})}

    async def capabilities(self):
        supported = self._platform_supported()
        can_rebuild = False
        if self._rebuilder.eligible() and not self._rebuilder._busy():
            try:
                self._rebuilder._snapshot()
                can_rebuild = True
            except (OSError, RuntimeError, ValueError):
                pass
        can_cleanup = False
        if platform.system() == 'Darwin' and not self._rebuilder._busy():
            try:
                can_cleanup = bool(self._rebuilder.redundant())
            except (OSError, RuntimeError, ValueError):
                pass
        return {'runtime_kind': 'lima' if platform.system() == 'Darwin' else 'external',
            'can_prepare': supported, 'can_acquire_installer': supported,
            'can_import_package': supported, 'can_import_runtime': supported,
            'apple_package_present': (self.library_path / 'verification.json').is_file(),
            'can_rebuild': can_rebuild,
            'can_cleanup_redundant': can_cleanup,
            **({'environment_action': self._environment_action} if self._environment_action else {}),
            'requires_sign_in': self._rebuilder.login_required,
            'can_cancel': self._prepare_task is not None and not self._prepare_task.done()}

    async def cancel(self):
        self._download_cancelled.set()
        task = self._prepare_task
        if task is not None and not task.done():
            if not task.cancelling():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if task is self._prepare_task and task.cancelled() and self._state['state'] == 'preparing':
                self._rebuilder.active = False
                self._set('stopped', 'runtime_cancelled')
        return dict(self._state)

    async def shutdown(self):
        self._download_cancelled.set()
        if self._prepare_task is not None and not self._prepare_task.done():
            self._prepare_task.cancel()
            await asyncio.gather(self._prepare_task, return_exceptions=True)
        config = self._lima()
        if config is None:
            return
        _, _, instance, service = config
        try:
            if self._owned_vm:
                await self._command("stop", instance)
            elif self._owned_service:
                await self._command("shell", instance, "systemctl", "--user", "stop", service)
        except Exception:
            pass
        finally:
            self._owned_vm = self._owned_service = False


_runtime = None


def get_runtime():
    global _runtime
    if _runtime is None:
        if platform.system() == 'Windows':
            from apple_runtime_windows_app import WindowsAppleRuntime
            _runtime = WindowsAppleRuntime()
        else:
            _runtime = AppleRuntime()
    return _runtime


router = APIRouter()


class ImportRuntime(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=4096)


@router.get("/status")
async def runtime_status():
    runtime = get_runtime()
    return {**await runtime.status(), **await runtime.capabilities()}


@router.post("/prepare")
async def runtime_prepare():
    from apple_integration import ensure_idle
    ensure_idle()
    return await get_runtime().begin_prepare()


@router.post("/repair")
async def runtime_repair():
    from apple_integration import ensure_idle
    ensure_idle()
    return await get_runtime().begin_prepare(repair=True)


@router.get('/capabilities')
async def runtime_capabilities():
    return await get_runtime().capabilities()


@router.post('/system-prepare')
async def runtime_system_prepare():
    from apple_integration import ensure_idle
    ensure_idle()
    if platform.system() != 'Windows':
        raise HTTPException(400, {'code': 'unsupported_platform'})
    return await get_runtime().begin_prepare(system=True)


@router.post('/cancel')
async def runtime_cancel():
    runtime = get_runtime()
    if platform.system() == 'Darwin':
        from apple_integration import _stop_auto_restore
        state = await runtime.cancel()
        await _stop_auto_restore()
        return {**state, **await runtime.capabilities()}
    if platform.system() == 'Windows':
        return await runtime.cancel()
    raise HTTPException(400, {'code': 'unsupported_platform'})


@router.post("/import")
async def runtime_import(body: ImportRuntime):
    from apple_integration import ensure_idle
    ensure_idle()
    return await get_runtime().import_runtime(body.path)


@router.post('/import-component')
async def runtime_import_component(body: ImportRuntime):
    from apple_integration import ensure_idle
    ensure_idle()
    if platform.system() not in ('Windows', 'Darwin'):
        raise HTTPException(400, {'code': 'unsupported_platform'})
    return await get_runtime().import_component(body.path)


@router.post("/import-package")
async def runtime_import_package(body: ImportRuntime):
    from apple_integration import ensure_idle
    ensure_idle()
    return await get_runtime().import_package(body.path)


@router.get("/diagnostics")
async def runtime_diagnostics():
    return await get_runtime().diagnostics()


class ConfirmRuntimeRecovery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recovery_id: str = Field(min_length=64, max_length=64, pattern=r'^[a-f0-9]{64}$')
    confirmed: bool = Field(strict=True)


class ConfirmRedundantCleanup(BaseModel):
    model_config = ConfigDict(extra='forbid')
    cleanup_id: str = Field(min_length=64, max_length=64, pattern=r'^[a-f0-9]{64}$')
    confirmed: bool = Field(strict=True)


async def _runtime_redundant(cleanup_id=None, confirmed=False):
    from apple_integration import ensure_idle, _session_lock
    from macos_runtime_rebuild import RebuildError
    if platform.system() != 'Darwin':
        raise HTTPException(400, {'code': 'unsupported_platform'})
    if _session_lock.locked():
        raise HTTPException(409, {'code': 'runtime_rebuild_busy'})
    async with _session_lock:
        try:
            return await get_runtime()._rebuilder.cleanup(cleanup_id=cleanup_id, confirmed=confirmed,
                check_idle=ensure_idle)
        except RebuildError as error:
            raise HTTPException(409, {'code': str(error)}) from None
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, asyncio.TimeoutError):
            raise HTTPException(409, {'code': 'runtime_rebuild_unavailable'}) from None


@router.post('/redundant/check')
async def runtime_check_redundant():
    return await _runtime_redundant()


@router.post('/redundant/confirm')
async def runtime_confirm_redundant(body: ConfirmRedundantCleanup):
    return await _runtime_redundant(body.cleanup_id, body.confirmed)


class ConfirmRuntimeRebuild(BaseModel):
    model_config = ConfigDict(extra='forbid')
    rebuild_id: str = Field(min_length=64, max_length=64, pattern=r'^[a-f0-9]{64}$')
    confirmed: bool = Field(strict=True)


async def _runtime_rebuild(rebuild_id=None, confirmed=False):
    from apple_integration import (ensure_idle, _session_lock, get_provider, _stop_auto_restore,
                                   _environment_removed)
    from macos_runtime_rebuild import RebuildError
    if platform.system() != 'Darwin':
        raise HTTPException(400, {'code': 'unsupported_platform'})
    ensure_idle()
    if _session_lock.locked():
        raise HTTPException(409, {'code': 'runtime_rebuild_busy'})
    async with _session_lock:
        ensure_idle()
        if get_provider().status().get('authenticated'):
            raise HTTPException(409, {'code': 'runtime_rebuild_healthy'})
        runtime = get_runtime()
        try:
            if rebuild_id is None:
                return await runtime._rebuilder.inspect()
            result = await runtime._rebuilder.begin(rebuild_id, confirmed=confirmed,
                session_guard=_session_lock, check_idle=ensure_idle, on_removed=_environment_removed)
            await _stop_auto_restore()
            return result
        except RebuildError as error:
            raise HTTPException(409, {'code': str(error)}) from None


@router.post('/rebuild/check')
async def runtime_check_rebuild():
    return await _runtime_rebuild()


@router.post('/rebuild/confirm')
async def runtime_confirm_rebuild(body: ConfirmRuntimeRebuild):
    return await _runtime_rebuild(body.rebuild_id, body.confirmed)


async def _runtime_recovery(action):
    from apple_integration import ensure_idle, _session_lock
    from apple_runtime_windows import WslRuntimeError
    ensure_idle()
    if platform.system() != 'Windows':
        raise HTTPException(400, {'code': 'unsupported_platform'})
    if _session_lock.locked():
        raise HTTPException(409, {'code': 'wsl_recovery_busy'})
    async with _session_lock:
        ensure_idle()
        try:
            return await action(get_runtime())
        except WslRuntimeError as error:
            # Only application-defined fixed codes cross the local API boundary.
            from wsl_diagnostics import RECORD_RECOVERY
            code = str(error)
            if code.removeprefix('wsl_recovery_') not in RECORD_RECOVERY:
                code = 'wsl_recovery_unavailable'
            raise HTTPException(409, {'code': code}) from None


@router.post('/recovery/check')
async def runtime_check_recovery():
    return await _runtime_recovery(lambda runtime: runtime.check_existing_environment())


@router.post('/recovery/confirm')
async def runtime_confirm_recovery(body: ConfirmRuntimeRecovery):
    return await _runtime_recovery(lambda runtime: runtime.recover_existing_environment(body.recovery_id, confirmed=body.confirmed))
