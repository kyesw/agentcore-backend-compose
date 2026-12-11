# Backend Integration Tests with docker compose and AWS Emulator on AgentCore Runtime Instances

Amazon Bedrock AgentCore Runtime Instances의 `PRIVILEGED` 권한 모드로 에이전트 세션 안에서 Docker 엔진을 실행하고, `docker compose`로 Kafka·Redis·[AWS Emulator](https://docs.aws.amazon.com/emulator/latest/userguide/what-is-service.html)를 띄워 Java 백엔드 서비스의 엔드 투 엔드 통합 테스트를 돌리는 예제입니다.

에이전트 런타임의 `capacityProviderConfiguration.operatingSystemConfiguration.linux.privilegeMode`를 `PRIVILEGED`로 지정하면 에이전트 컨테이너가 `docker run --privileged`와 같은 권한으로 실행되어, 에이전트가 자기 세션 안에서 컨테이너 엔진을 운영할 수 있습니다([개발자 안내서](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-instances-privilege-mode.html)). AWS 관리형 서비스는 AWS Emulator가 대신하므로 테스트에 AWS 계정의 실제 리소스가 필요 없습니다. 이 예제는 그 위에서 다음을 확인합니다.

- `PRIVILEGED` 컨테이너 에이전트 안에서 dockerd 실행 (데이터는 capacity provider 볼륨, 유닉스 소켓만 사용)
- 노트북에서 쓰는 compose 파일 그대로 Kafka, Redis, AWS Emulator를 띄우고 Gradle로 JUnit 통합 테스트 실행
- 애플리케이션 코드 변경 없이(엔드포인트 설정만으로) DynamoDB, S3, SQS, STS 호출을 AWS Emulator로 보내기
- `STANDARD` 모드에서는 dockerd가 시작되지 않는 것, `PRIVILEGED` 세션에 `STANDARD` 에이전트가 붙지 못하는 것
- AWS Emulator를 compose 서비스로 두는 배치와 에이전트 안의 네이티브 프로세스로 두는 배치
- 미리 빌드한 이미지, Gradle 캐시, 볼륨 처리량, 인스턴스 유형(Graviton 포함)에 따른 콜드 스타트 차이와 여러 세션 동시 실행

## 구성

```
.
├── lab.py                        # setup / images / runtimes / capacity / scenario / invoke / cleanup
├── agent/
│   ├── agent.py                  # 프로브 에이전트 (GET /ping, POST /invocations): dockerd와 compose 스택을 다룸
│   ├── Dockerfile                # docker:dind + python3 + tini + app/ + compose/
│   └── Dockerfile.host-emulator  # Amazon Linux 2023 + Docker 정적 바이너리 + AWS Emulator RPM (네이티브 배치)
├── app/                          # 테스트 대상 Java 17 서비스 (order-pipeline)와 JUnit 통합 테스트
├── compose/
│   ├── docker-compose.yml        # Kafka, Redis, AWS Emulator, Gradle 테스트 러너
│   ├── docker-compose.host-emulator.yml  # AWS Emulator를 에이전트의 네이티브 프로세스로 쓰는 배치
│   ├── aws-emulator/Dockerfile   # AWS Emulator 이미지 (RPM, 멀티 스테이지)
│   └── test-runner/Dockerfile    # Gradle 의존성 캐시를 넣은 테스트 러너 이미지
├── tests/                        # AWS 없이 실행하는 에이전트와 lab.py 테스트
└── requirements.txt
```

```
InvokeAgentRuntime / InvokeAgentRuntimeCommand (runtimeSessionId = S)
        │
        ▼
┌──────────── capacity provider (LINUX_X86_64 또는 LINUX_ARM64) ─────────────────────────────┐
│  세션 S = EC2 인스턴스 1대, 보안 그룹 인바운드 없음, NAT 게이트웨이로 이미지 받기              │
│  ┌──────────── compose 런타임 (PRIVILEGED) ─────────────────────────────────────────────┐ │
│  │ agent.py ── dockerd (unix 소켓, --data-root=/mnt/work/docker, IMDS 차단 규칙)          │ │
│  │                └─ compose 프로젝트 orders-it                                           │ │
│  │                     kafka   redis   aws-emulator ◄── tests (Gradle, 에뮬레이터 네임스페이스 공유) │ │
│  └───────────────────────────────────────────────────────────────────────────────────────┘ │
│  세션 볼륨 /mnt/work: dockerd 데이터, 테스트 프로젝트 사본                                     │
└────────────────────────────────────────────────────────────────────────────────────────────┘
```

테스트 대상 `order-pipeline`은 `POST /orders` 요청을 받아 Redis로 멱등성 키를 확인하고, DynamoDB에 주문을, S3에 영수증을 쓰고, Kafka에 `OrderPlaced` 이벤트를 발행합니다. 같은 프로세스의 워커가 이벤트를 소비해 DynamoDB 상태를 조건부 업데이트로 `FULFILLED`로 바꾸고, SQS로 알림을 보내고, Redis 캐시를 갱신합니다. 통합 테스트(`app/src/test`)는 전체 흐름, 멱등성, Kafka 재전송 시 중복 알림 방지, 동시 주문 25건, 입력 검증, AWS 오류 형태(`ConditionalCheckFailedException`, `ValidationException`, `NoSuchKey`, `QueueDoesNotExist`)를 확인합니다. 테스트는 `AWS_ENDPOINT_URL`이 설정되어 있고 STS가 에뮬레이터 계정 `000000000000`을 돌려줄 때만 실행되므로, 설정이 잘못되어도 실제 AWS 계정에 리소스를 만들지 않습니다.

`agent.py`는 정해진 동작(`diag`, `engine`, `emulator`, `registry_login`, `up`, `test`, `job`, `report`, `ps`, `logs`, `engine_log`, `down`)만 받고, 페이로드의 명령 문자열을 실행하지 않습니다. 서비스 이름, 작업 이름, 레지스트리 주소, 이미지 URI는 정해진 형식만 받아들입니다.

## 사전 준비

- AWS 계정과 자격 증명, Runtime Instances를 쓸 수 있는 리전 (측정: `ap-northeast-2`)
- Python 3.10 이상, `pip install -r requirements.txt` (boto3 1.44 이상)
- buildx가 있는 Docker. `images`는 기본으로 `linux/amd64`와 `linux/arm64` 이미지를 함께 빌드합니다 (다른 아키텍처는 QEMU 에뮬레이션으로 빌드)
- 로컬에서 먼저 확인할 때는 Docker만 있으면 됩니다

## 로컬에서 먼저 실행하기

compose 스택은 AgentCore와 상관없이 그대로 동작합니다. Apple silicon에서는 `EMU_RPM_ARCH=aarch64`를 지정하세요.

```bash
cd compose
docker compose up -d --wait kafka redis aws-emulator
docker compose --profile test run --rm tests
docker compose --profile test down -v
```

## AgentCore Runtime Instances에서 실행

```bash
pip install -r requirements.txt

# VPC(NAT 포함), IAM 역할, ECR 리포지토리, capacity provider (m8i.xlarge)
python lab.py --region ap-northeast-2 setup
#   기존 네트워크를 쓰려면: setup --subnets subnet-aaa,subnet-bbb --security-group sg-ccc (인바운드 규칙 없는 보안 그룹)

python lab.py images      # agent, agent_hostemu, aws_emulator, test_runner 이미지를 빌드해 ECR에 올림
python lab.py runtimes    # compose (PRIVILEGED), standard (STANDARD), hostemu (PRIVILEGED)

python lab.py scenario standard                  # STANDARD에서는 dockerd가 시작되지 않음
python lab.py scenario compose                   # 세션 안에서 에뮬레이터 이미지를 빌드해 compose up, 테스트 2회
python lab.py scenario compose --prebuilt        # 미리 빌드한 에뮬레이터·테스트 러너 이미지를 받아서 사용
python lab.py scenario host-emulator             # AWS Emulator를 에이전트의 네이티브 프로세스로 실행
python lab.py scenario scale --sessions 5 --prebuilt   # 새 세션 5개를 동시에

# 다른 인스턴스 유형이나 볼륨 처리량: capacity provider는 만든 뒤 바꿀 수 없으므로 새로 만들어 런타임을 붙입니다
python lab.py capacity --instance-type m8g.xlarge                          # Graviton (LINUX_ARM64)
python lab.py capacity --instance-type m8i.xlarge --throughput 1000        # gp3 1000 MiB/s, 6000 IOPS
python lab.py scenario scale --sessions 3 --prebuilt --runtime compose_m8g_xlarge

python lab.py invoke compose diag --session <id>   # 동작 하나 호출
python lab.py cleanup
```

결과는 `.lab_data/<region>/results/*.json`에 남습니다. `.lab_data/`는 Git에 올라가지 않습니다.

## 동작 방식

- **dockerd**: `docker:dind` 이미지의 `dockerd-entrypoint.sh`가 cgroup v2 중첩을 준비합니다. 인자 없이 실행하면 인증 없는 `tcp://0.0.0.0:2375`를 추가하므로, `--host=unix:///var/run/docker.sock`과 `--data-root=/mnt/work/docker`를 명시합니다. 컨테이너 엔진의 데이터는 개발자 안내서대로 capacity provider 볼륨에 둡니다.
- **AWS Emulator 연결**: 에뮬레이터는 기본값인 `127.0.0.1:9297`에서 듣고, 인증서도 루프백 주소용입니다. 테스트 러너를 `network_mode: service:aws-emulator`로 에뮬레이터와 같은 네트워크 네임스페이스에 두어 `https://127.0.0.1:9297`로 접근하게 했습니다. 에뮬레이터가 모드 0600으로 쓰는 키와 `truststore.p12`를 읽도록 같은 uid(1000)로 실행하고, 신뢰 저장소는 Gradle이 아닌 테스트 JVM에만 지정합니다(`app/build.gradle.kts`).
- **AWS SDK 설정**: `Aws.java`는 `AWS_ENDPOINT_URL`이 있을 때만 엔드포인트, S3 경로 방식 주소, 호스트 접두사 주입 끄기를 적용합니다. 실제 AWS에서의 동작은 바뀌지 않습니다.
- **미리 빌드한 이미지**: `--prebuilt`는 호출하는 쪽이 이 리포지토리의 이미지 받기만 허용한 IAM 역할(`<name>-pull-*`)로 ECR 토큰을 발급해 `registry_login` 동작으로 넘깁니다. 에이전트는 호출자의 자격 증명을 보지 않습니다.
- **세션 ID**: 끝난 세션의 `runtimeSessionId`로 다시 호출하면 새 인스턴스에 이전 세션의 `/mnt/work` 내용이 다시 마운트되었습니다(이미지 캐시가 남음). 새 세션 ID는 빈 볼륨으로 시작합니다. 이 동작에 의존하기 전에 개발자 안내서의 볼륨 수명 설명을 확인하세요.

## 보안 참고

- 인바운드 경로가 없습니다. 보안 그룹에 인바운드 규칙이 없고, Instances 에이전트에는 `InvokeAgentRuntime`으로만 닿습니다. dockerd는 TCP 리스너가 없고, 기본 compose 파일의 서비스는 포트를 게시하지 않습니다.
- **인스턴스 메타데이터(IMDS)**: 에이전트 컨테이너(권한 모드와 관계없이)와 `network_mode: host` 컨테이너는 IMDSv2로 capacity provider 인스턴스 역할의 자격 증명을 받을 수 있었습니다. bridge 네트워크 컨테이너는 홉 제한으로 닿지 않았습니다. 그래서 `engine` 동작이 dockerd를 시작한 뒤 `iptables -I OUTPUT -d 169.254.169.254/32 -j REJECT`와 같은 규칙을 `DOCKER-USER` 체인에도 넣습니다(`LAB_BLOCK_IMDS=0`으로 끌 수 있음).
- **Kafka JMX**: `apache/kafka` 이미지는 기본으로 인증 없는 JMX를 모든 주소에 엽니다. compose 파일에서 `KAFKA_JMX_OPTS=-Dcom.sun.management.jmxremote=false`로 끄고, Kafka는 항상 자기 네트워크 네임스페이스에서 실행합니다.
- `PRIVILEGED` 에이전트는 인스턴스의 root입니다. 이미지에 넣은 신뢰할 수 있는 코드를 실행하는 테스트 러너에 쓰고, 신뢰할 수 없는 코드를 실행하려면 별도의 격리를 설계하세요. `InvokeAgentRuntimeCommand`도 에이전트와 같은 권한으로 실행되므로 호출할 수 있는 주체를 IAM으로 제한하세요.
- 테스트 컨테이너에는 에뮬레이터가 실행마다 만드는 키만 들어가고, `AWS_EC2_METADATA_DISABLED=true`로 SDK가 IMDS에서 자격 증명을 찾지 않습니다. AWS Emulator는 IAM 정책을 AWS와 같은 방식으로 평가하지 않으므로 보안 테스트에는 쓰지 마세요.
- AWS Emulator RPM은 빌드할 때 `downloads.aws.com`에서 HTTPS로 받으며, 이 예제는 GPG 서명을 확인하지 않습니다. 확인 절차는 [사용자 안내서](https://docs.aws.amazon.com/emulator/latest/userguide/getting-started-linux.html)에 있습니다.

## 비용과 정리

존재하는 동안 NAT 게이트웨이(`--subnets`를 쓰지 않은 경우), ECR 저장 비용, 살아 있는 세션마다 EC2 인스턴스 한 대와 EBS 볼륨이 청구됩니다. Runtime Instances는 EC2 비용에 AgentCore 관리 수수료를 더해 청구합니다. 시나리오는 끝나면 세션을 종료하고(`--keep` 제외), `cleanup`은 세션, 런타임, capacity provider, ECR 리포지토리, 로그 그룹, 이 스크립트가 만든 네트워크, IAM 역할을 삭제합니다. `--subnets`로 지정한 기존 네트워크는 삭제하지 않습니다.

## 라이선스

MIT-0. [LICENSE](LICENSE)를 참고하세요.
